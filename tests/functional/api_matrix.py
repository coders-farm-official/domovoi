"""Call every API route as every kind of caller and judge the answers.

    python api_matrix.py --inventory inventory.json [--area SLUG ...]
                         [--route-filter REGEX] [--first-check auth-public]
                         [--current runs/current.json] [--plan-only] -o OUT_DIR

The inventory comes from inventory.py (its ``api`` items carry the method,
path, ``details.auth`` tier, ``details.dep_auth`` / ``details.gate_in``
and ``details.area``). The target is the CURRENT ft.py run
(``ft.py up --with-core``): its ``current.json`` names the throwaway web
and core addresses, the admin bearer and the household device token.
Nothing else is ever dialled: every address goes through
``_safety.check_url`` and must be on this machine's loopback.

Callers (CALLERS), all against the throwaway:

* ``signed out``     no credential at all;
* ``paired device``  the household token (``X-Device-Token``) ft.py read;
* ``member``         a household member's own phone: the runner registers
  a device (``POST /api/devices/register``, asking for a device key), turns
  "New people can add themselves" on as the admin, has the device ask for
  "Someone new" (``POST /api/devices/{id}/claim-requests``,
  ``kind: new_person``), which adds the person and makes the device
  theirs, then puts the switch back. It then calls with the household
  token and its device key (``X-Domovoi-Device-Key``);
* ``admin``          the run's admin bearer;
* ``wrong token``    a random bearer (never a wrong device token: that
  would throttle this machine's household-token checks for the rest of
  the run).

Each route gets one request per caller: path parameters filled with ids
nothing has (``987654321``, ``matrix-none``), no query string, ``{}`` as
the body of a POST/PUT/PATCH and none for a DELETE, and
``X-Requested-With`` on every call (the web refuses a write without it
before routing, which would read as a refusal). Writes are sent: it is
all throwaway. Skipped, and marked:

* ``EGRESS``           the route reaches beyond this machine (updates,
                       model/app/voice/runtime downloads, Tor and friend
                       houses, ListenBrainz, LRCLIB, Cover Art Archive, ICS
                       feeds, podcast/news feeds, plugin repos, image
                       pulls, LAN discovery);
* ``FIXED-CONTAINER``  it starts or stops a container whose name is fixed
                       machine-wide (the Tor daemon, the wake trainer, the
                       container guard's checks and the player image);
* ``DESTRUCTIVE``      it restarts or shuts down the core, restores a
                       backup over the database or wipes a whole table;
* ``WEBSOCKET``        a websocket (not an HTTP route; not run here).

Routes that change the callers' own credentials (sign out, password,
household token set/rotate) run LAST, without their admin call (that
would end the run's admin session or rotate the household token). Every
200 calls, and at the end, the run checks the admin bearer and the
household token still work; when one stopped working it stops there and
says after which route.

Verdict per cell, from the route's expected tier
------------------------------------------------

Tiers rank ``public < guest < read < member < admin < secret``. A caller
is AT a tier it satisfies (signed out / wrong token: public; paired
device: up to read; member: up to member; admin: up to admin; nobody:
secret) and BELOW the rest. Two pairs are ambiguous and never judged on
auth: signed out on a ``guest`` route (guest access may be on) and a
paired device on a ``member`` route (the answer depends on whose data).

* ``OPEN-GAP``    a caller BELOW the tier got an answer that shows it
  passed auth: any 2xx; or — only when the route's own FastAPI
  dependency (``dep_auth``) is above the caller — a 404, a 422 or any
  other 4xx that is not 401/403/405/429. FastAPI resolves a route's
  dependencies before it validates the path, query and body and before
  the handler runs, so a dependency that refuses has answered 401/403
  before any 404 or 422 could exist. That proof does NOT hold for a gate
  the handler applies itself, or one the core applies to a web route that
  forwards (``gate_in`` ``handler`` / ``core``): there the 422 of a
  missing body, or the handler's own 404, comes first, so only a 2xx
  counts. A router 404 (``{"detail": "Not Found"}``: no route matched)
  and the routes that 404 on purpose before any auth (PRE_AUTH_404: a
  plugin's own files) never count.
* ``TOO-STRICT``  a caller AT the tier got 401 or 403. Not for routes whose
  request carries its own credential (BODY_CREDENTIAL: sign-in, setup,
  resume, a phone grant swap, a setup code in the path): their dummy
  credential is refused whatever the caller. A 403 on a ``member`` route
  is the data scope, not the tier.
* ``SERVER-ERROR`` any 5xx; ``NO-ANSWER`` no HTTP answer at all.
* ``OK``          everything else (a refusal below the tier; 429 is noted
                  as throttled; a 404/422 the rule above cannot read).

A route's verdict is its worst cell (OPEN-GAP > TOO-STRICT > SERVER-ERROR
> NO-ANSWER > OK).

``--first-check auth-public`` runs only the routes the inventory tiers
``public`` in the auth areas (an area named ``auth``), and adds, per
route, the lowest caller the route let in (``observed``): a route the
inventory calls public that refuses everyone below the admin is a
TIERING finding (the inventory is wrong), one that lets a signed-out
caller in is OPEN.

Outputs in OUT_DIR:

* ``matrix-results.json``  every route, its tags and each caller's status,
  verdict and note; the callers; per-area counts;
* ``matrix-summary.txt``   per area: routes, tested, gaps, too strict,
  server errors, skipped (by mark);
* ``fail-items.json``      per area card (``area:<slug>``): one summary
  line and the checklist items to add, ONLY for routes that failed
  (``FAIL <VERDICT> · <METHOD> <path> · <callers and statuses> ⟦<key>⟧``;
  a card may name its area as ``area:<slug>`` or ``area:<area name>``),
  the form ``board_sync.py --fail-items-only`` leaves alone.

Stdlib only.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import secrets
import socket
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _safety  # noqa: E402
import board_sync  # noqa: E402

TIER_RANK = ("public", "guest", "read", "member", "admin", "secret")
CALLERS = ("signed out", "paired device", "member", "admin", "wrong token")
SATISFIES = {
    "signed out": {"public"},
    "wrong token": {"public"},
    "paired device": {"public", "guest", "read"},
    "member": {"public", "guest", "read", "member"},
    "admin": {"public", "guest", "read", "member", "admin"},
}
AMBIGUOUS = {("guest", "signed out"), ("member", "paired device")}
VERDICT_ORDER = ("OPEN-GAP", "TOO-STRICT", "SERVER-ERROR", "NO-ANSWER", "OK")
FAIL_VERDICTS = ("OPEN-GAP", "TOO-STRICT", "SERVER-ERROR", "NO-ANSWER")

DEVICE_TOKEN_HEADER = "X-Device-Token"
DEVICE_KEY_HEADER = "X-Domovoi-Device-Key"
DEVICE_ID_HEADER = "X-Domovoi-Device-Id"

_NON_GET = r"(?:POST|PUT|PATCH|DELETE)"

# (mark, why, method regex, path regex). The first rule that matches a
# route marks it; a route may carry several marks (all are recorded).
SKIP_RULES: tuple[tuple[str, str, str, str], ...] = (
    ("DESTRUCTIVE", "restarts the core", _NON_GET, r"/(core|version)/restart$|/restart-core$"),
    ("DESTRUCTIVE", "shuts the core down", _NON_GET, r"/shutdown$|/power-off$"),
    ("DESTRUCTIVE", "restores a backup over the database", _NON_GET, r"/backup/restore$"),
    ("DESTRUCTIVE", "wipes a whole table", _NON_GET, r"/delete-all$|/reset-admin$|/factory-reset$"),
    ("FIXED-CONTAINER", "the container guard's checks and the player image", _NON_GET,
     r"/containers/(check|mpd-image|incidents)"),
    ("FIXED-CONTAINER", "the Tor daemon and the friend-house listener", _NON_GET, r"friend[-_]houses"),
    ("FIXED-CONTAINER", "the wake-word trainer", _NON_GET, r"/(wake-words/[^/]+|wake)/train(/|$)|/trainer/"),
    ("EGRESS", "an update check, pull or channel switch", ".*",
     r"/version($|/(check|pull|channel))|/(mac|windows)/update|windows[-/]request|/offline-kit/update"),
    ("EGRESS", "a model download or the model catalogue", ".*", r"/models/(pull|catalog)"),
    ("EGRESS", "a plugin repo or plugin update", ".*", r"/plugins/(install|updates)|/plugins/[^/]+/upgrade$"),
    ("EGRESS", "an app, runtime, setup or font download", _NON_GET, r"/fetch$"),
    ("EGRESS", "a satellite upgrade", _NON_GET, r"/upgrade$"),
    ("EGRESS", "a voice or wake-word download", _NON_GET, r"/default/download$|/voices/piper$"),
    ("EGRESS", "Tor (away chat, friend houses)", ".*", r"/away(/|$)|friend[-_]houses|/tor(/|$)"),
    ("EGRESS", "ListenBrainz", ".*", r"listenbrainz"),
    ("EGRESS", "LRCLIB lyrics", ".*", r"/lyrics$"),
    ("EGRESS", "Cover Art Archive / tag enrichment", ".*", r"/cover-art/(check|names)|/enrich(/|$)"),
    ("EGRESS", "an ICS calendar feed", ".*", r"/calendar/sources|\.ics\b|/ics(/|$)"),
    ("EGRESS", "a podcast or news feed", ".*",
     r"/podcasts/(poll|discover)|/podcasts/subscriptions($|/[^/]+/(artwork|episodes))"
     r"|/news/(poll|feeds)|/news/topics/[^/]+/feeds"),
    ("EGRESS", "an internet search or report", ".*",
     r"search-test|search-helper|/help/report|lookup-sources|/chat/resync"),
    ("EGRESS", "a download from a URL", _NON_GET, r"add-by-url|/recipes/import$"),
    ("EGRESS", "an offline kit or USB stick build", _NON_GET, r"/offline-kit(/build)?$|/usb-stick(/build)?$"),
    ("EGRESS", "LAN discovery", _NON_GET, r"/printers/discover$"),
)
# Run last, never as the admin: they end or replace the callers' credentials.
CREDENTIAL_RULES = (
    (_NON_GET, r"^/api/auth/(logout|password)$"),
    (_NON_GET, r"/device-token(/rotate)?$"),
)
# The request's own credential is a dummy: a 401/403 there is that, not
# the caller's tier.
BODY_CREDENTIAL = re.compile(
    r"^/api/auth/(login|setup|resume|logout|phone-grant/exchange|phone-grant/revoke)$"
    r"|/satellite-setup/(codes|download)/|^/v1/(windows|mac|host)/|^/win/|^/join(/|$)"
    r"|/player-relay/|/room-media/")
# 404 before any auth, on purpose.
PRE_AUTH_404 = re.compile(r"^/plugins/|\{[a-z_]+:path\}")

_STR_PARAMS = {"slug", "name", "house", "key", "lock", "asset", "probe", "space", "code",
               "token", "token_hash", "sid", "kind", "lang", "section", "tab"}


# ---------------------------------------------------------------------------
# Routes


@dataclass
class Route:
    key: str
    kind: str
    method: str
    path: str
    service: str
    tier: str
    dep_auth: str
    gate_in: str
    area: str
    slug: str
    marks: list[str] = field(default_factory=list)
    why: str = ""
    credential: bool = False

    @property
    def label(self) -> str:
        return f"{'WS' if self.kind == 'ws' else self.method} {self.path}"


def route_of(item: dict) -> Route:
    d = item.get("details") or {}
    tier = d.get("auth") or "handler"
    # An inventory from before handler-gate detection: its tier is the
    # dependency tier.
    dep = d.get("dep_auth") or tier
    gate_in = d.get("gate_in") or ("dependency" if dep in TIER_RANK and dep != "public" else "none")
    area = item.get("area") or d.get("area") or ""
    r = Route(key=item["key"], kind=item["kind"], method=d.get("method") or "GET", path=d.get("path") or "",
              service=d.get("service") or "", tier=tier, dep_auth=dep, gate_in=gate_in, area=area,
              slug=board_sync.area_slug(area) if area else "")
    if r.kind == "ws":
        r.marks, r.why = ["WEBSOCKET"], "a websocket"
        return r
    whys = []
    for mark, why, mre, pre in SKIP_RULES:
        if re.fullmatch(mre, r.method) and re.search(pre, r.path, re.I):
            if mark not in r.marks:
                r.marks.append(mark)
            whys.append(why)
    r.why = "; ".join(dict.fromkeys(whys))
    r.credential = any(re.fullmatch(m, r.method) and re.search(p, r.path) for m, p in CREDENTIAL_RULES)
    return r


def fill_path(path: str) -> str:
    def one(m: re.Match) -> str:
        name, conv = m.group(1), m.group(2)
        if conv == "path":
            return "matrix-none/none.txt"
        if name in _STR_PARAMS:
            return "matrix-none"
        return "987654321"
    return re.sub(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::([a-z]+))?\}", one, path)


def select(items: Iterable[dict], areas: list[str] | None = None, route_filter: str | None = None,
           first_check: str | None = None) -> list[Route]:
    out = []
    rx = re.compile(route_filter) if route_filter else None
    want = {a.lower() for a in areas or []}
    for it in items:
        if it.get("kind") not in ("api", "ws"):
            continue
        r = route_of(it)
        if want and r.slug not in want and r.area.lower() not in want:
            continue
        if rx and not (rx.search(r.key) or rx.search(r.label)):
            continue
        if first_check == "auth-public":
            if r.tier != "public" or not is_auth_area(r.area):
                continue
        out.append(r)
    return out


def is_auth_area(area: str) -> bool:
    return bool(re.search(r"(^|[:/_-])auth($|[/_-])", area.lower()))


# ---------------------------------------------------------------------------
# Verdicts


def below(caller: str, tier: str) -> bool:
    return tier in TIER_RANK and tier not in SATISFIES[caller] and (tier, caller) not in AMBIGUOUS


def at(caller: str, tier: str) -> bool:
    return tier in SATISFIES[caller] and (tier, caller) not in AMBIGUOUS


def router_404(detail: str) -> bool:
    return (detail or "").strip() == "Not Found"


def judge(route: Route, caller: str, status: int, detail: str = "") -> tuple[str, str]:
    """(verdict, note) for one answer. See the module docstring."""
    if status == 0:
        return "NO-ANSWER", detail or "no HTTP answer"
    if status >= 500:
        return "SERVER-ERROR", f"{status}"
    if route.tier not in TIER_RANK:
        return "OK", f"no expected tier ({route.tier}): read the code"
    if (route.tier, caller) in AMBIGUOUS:
        return "OK", "not judged on auth (guest access / whose data)"
    refused = status in (401, 403)
    if status == 429:
        return "OK", "throttled"
    if below(caller, route.tier):
        if 200 <= status < 300:
            return "OPEN-GAP", f"{status} below tier {route.tier}"
        if refused or status == 405:
            return "OK", ""
        # Only the route's own dependency refuses before validation and the
        # handler: a caller below IT that got this far passed it.
        if not (route.dep_auth in TIER_RANK and route.dep_auth != "public" and below(caller, route.dep_auth)):
            return "OK", f"{status}: the gate runs in the {route.gate_in}, so only a 2xx would show a gap"
        if status == 404 and (router_404(detail) or PRE_AUTH_404.search(route.path)):
            return "OK", "404 before auth (no route / on purpose)"
        return "OPEN-GAP", (f"{status} below the route's dependency tier {route.dep_auth}: "
                            "FastAPI runs that dependency before this answer")
    if at(caller, route.tier) and refused:
        if BODY_CREDENTIAL.search(route.path):
            return "OK", f"{status}: the request's own (dummy) credential"
        if route.tier == "member" and status == 403:
            return "OK", "403 on a member route: the data scope"
        return "TOO-STRICT", f"{status} at tier {route.tier}"
    return "OK", ""


def worst(verdicts: Iterable[str]) -> str:
    vs = list(verdicts)
    for v in VERDICT_ORDER:
        if v in vs:
            return v
    return "OK"


def observed_floor(cells: dict[str, dict]) -> str | None:
    """The lowest caller a route let in: the first (signed out, wrong
    token, paired device, member, admin) that got a 2xx, or any other
    non-refusal once a caller below it was refused (the gate sits between
    them). A 422 or 404 nobody below was refused for proves nothing: the
    handler may answer it before its own check."""
    refused_below = False
    for c in ("signed out", "wrong token", "paired device", "member", "admin"):
        s = (cells.get(c) or {}).get("status")
        if not isinstance(s, int) or not s or s == 429 or s >= 500:
            continue
        if s in (401, 403):
            refused_below = True
            continue
        if 200 <= s < 300 or refused_below:
            return c
    return None


# ---------------------------------------------------------------------------
# HTTP


@dataclass
class Answer:
    status: int
    detail: str = ""
    body: object = None


Transport = Callable[[str, str, dict, bytes | None], Answer]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return None


def _detail(raw: bytes) -> tuple[str, object]:
    try:
        body = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return raw[:200].decode("utf-8", "replace"), None
    d = body.get("detail") if isinstance(body, dict) else None
    return (d if isinstance(d, str) else json.dumps(d)[:200] if d is not None else ""), body


def urllib_transport(timeout: float = 15.0) -> Transport:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def send(method: str, url: str, headers: dict, body: bytes | None) -> Answer:
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            resp = opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            try:
                raw = e.read(8192)
            except (OSError, socket.timeout):
                raw = b""
            d, b = _detail(raw)
            return Answer(e.code, d, b)
        except (urllib.error.URLError, OSError, socket.timeout) as e:
            return Answer(0, f"{type(e).__name__}: {e}"[:200])
        with resp:
            raw = b""
            if "event-stream" not in (resp.headers.get("content-type") or ""):
                try:
                    raw = resp.read1(8192)
                except (OSError, socket.timeout):
                    raw = b""
            d, b = _detail(raw)
            return Answer(resp.status, d, b)

    return send


def check_base(url: str, what: str) -> str:
    _safety.check_url(url, what)
    host = (urlsplit(url).hostname or "").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit(f"refusing {what} {url}: the matrix only calls a throwaway on this machine's loopback")
    return url.rstrip("/")


# ---------------------------------------------------------------------------
# Callers


@dataclass
class Run:
    web_url: str
    core_url: str
    admin_token: str
    device_token: str
    device_header: str = DEVICE_TOKEN_HEADER


class Matrix:
    def __init__(self, run: Run, transport: Transport, log: Callable[[str], None] = print) -> None:
        self.run = run
        self.send = transport
        self.log = log
        self.callers: dict[str, dict] = {}
        self.wrong = "matrix-" + secrets.token_urlsafe(24)
        self.member: dict | None = None

    # -- requests
    def base(self, route_service: str) -> str:
        return self.run.core_url if route_service == "core" else self.run.web_url

    def headers(self, caller: str, *, json_body: bool) -> dict:
        h = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json",
             "User-Agent": "domovoi-api-matrix"}
        if json_body:
            h["Content-Type"] = "application/json"
        if caller == "paired device":
            h[self.run.device_header] = self.run.device_token
        elif caller == "member" and self.member:
            h[self.run.device_header] = self.run.device_token
            h[DEVICE_KEY_HEADER] = self.member["device_key"]
            h[DEVICE_ID_HEADER] = self.member["device_id"]
        elif caller == "admin":
            h["Authorization"] = f"Bearer {self.run.admin_token}"
        elif caller == "wrong token":
            h["Authorization"] = f"Bearer {self.wrong}"
        return h

    def call(self, caller: str, method: str, url: str, payload: object = None) -> Answer:
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        return self.send(method, url, self.headers(caller, json_body=body is not None), body)

    # -- setup
    def setup_callers(self) -> None:
        for c in CALLERS:
            self.callers[c] = {"available": True}
        if not self.run.device_token:
            self.callers["paired device"] = {"available": False, "why": "the run has no device token"}
        try:
            self.member = self._make_member()
            self.callers["member"] = {"available": True, "device_id": self.member["device_id"],
                                      "person_id": self.member.get("person_id")}
        except RuntimeError as e:
            self.member = None
            self.callers["member"] = {"available": False, "why": str(e)}
            self.log(f"api_matrix: no member caller: {e}")

    def _make_member(self) -> dict:
        web = self.run.web_url
        tag = secrets.token_hex(3)
        device_id = f"api-matrix-{tag}"
        a = self.call("paired device", "POST", f"{web}/api/devices/register",
                      {"device_id": device_id, "name": f"API matrix member {tag}", "platform": "web",
                       "want_device_key": True})
        key = (a.body or {}).get("device_key") if isinstance(a.body, dict) else None
        if a.status != 200 or not key:
            raise RuntimeError(f"register: {a.status} {a.detail}")
        self.member = {"device_id": device_id, "device_key": key}
        was = self.call("paired device", "GET", f"{web}/api/people/self-add")
        was_on = bool((was.body or {}).get("on")) if isinstance(was.body, dict) else False
        try:
            if not was_on:
                s = self.call("admin", "PUT", f"{web}/api/people/self-add", {"on": True})
                if s.status != 200:
                    raise RuntimeError(f"self-add on: {s.status} {s.detail}")
            ask = self.call("member", "POST", f"{web}/api/devices/{device_id}/claim-requests",
                            {"kind": "new_person", "name": f"Matrix Member {tag}"})
            if ask.status not in (200, 201):
                raise RuntimeError(f"new person: {ask.status} {ask.detail}")
            body = ask.body if isinstance(ask.body, dict) else {}
            dev = body.get("device") or {}
            pid = body.get("person_id") or dev.get("owner_person_id")
        finally:
            if not was_on:
                self.call("admin", "PUT", f"{web}/api/people/self-add", {"on": False})
        return {"device_id": device_id, "device_key": key, "person_id": pid}

    # -- health
    def credentials_ok(self) -> tuple[bool, str]:
        web = self.run.web_url
        a = self.call("admin", "GET", f"{web}/api/auth/status")
        if not (a.status == 200 and isinstance(a.body, dict) and a.body.get("authenticated")):
            return False, f"the admin bearer stopped working (auth status {a.status})"
        if self.callers.get("paired device", {}).get("available"):
            d = self.call("paired device", "GET", f"{web}/api/rooms")
            if d.status in (401, 403):
                return False, f"the household token stopped working (GET /api/rooms {d.status})"
        return True, ""

    # -- the run
    def plan(self, routes: list[Route]) -> list[tuple[Route, str]]:
        """Every (route, caller) to send, in order: the ordinary routes as
        every caller but the wrong token, then as the wrong token, then the
        credential routes (never as the admin)."""
        normal = [r for r in routes if not r.marks and not r.credential]
        cred = [r for r in routes if not r.marks and r.credential]
        jobs = [(r, c) for r in normal for c in CALLERS if c != "wrong token"]
        jobs += [(r, "wrong token") for r in normal]
        jobs += [(r, c) for r in cred for c in CALLERS if c != "admin"]
        return jobs

    def run_all(self, routes: list[Route], check_every: int = 200) -> dict:
        cells: dict[str, dict[str, dict]] = {r.key: {} for r in routes}
        aborted = None
        jobs = self.plan(routes)
        for n, (r, caller) in enumerate(jobs, 1):
            if not self.callers.get(caller, {}).get("available"):
                cells[r.key][caller] = {"status": None, "verdict": "SKIP",
                                        "note": f"no {caller} caller: {self.callers[caller].get('why', '')}"}
                continue
            url = self.base(r.service) + fill_path(r.path)
            payload = {} if r.method in ("POST", "PUT", "PATCH") else None
            t0 = time.monotonic()
            ans = self.call(caller, r.method, url, payload)
            ms = int((time.monotonic() - t0) * 1000)
            verdict, note = judge(r, caller, ans.status, ans.detail)
            cells[r.key][caller] = {"status": ans.status, "verdict": verdict, "note": note,
                                    "detail": (ans.detail or "")[:160], "ms": ms}
            if n % check_every == 0 or n == len(jobs) or r.credential:
                ok, why = self.credentials_ok()
                if not ok:
                    aborted = {"after": r.key, "caller": caller, "why": why, "sent": n, "of": len(jobs)}
                    self.log(f"api_matrix: stopping: {why} (last sent: {caller} {r.label})")
                    break
        for r in routes:
            if r.credential and "admin" not in cells[r.key] and not r.marks:
                cells[r.key]["admin"] = {"status": None, "verdict": "SKIP",
                                         "note": "not sent as the admin: it would end the run's credentials"}
        return {"cells": cells, "aborted": aborted}


# ---------------------------------------------------------------------------
# Results


def build_results(routes: list[Route], cells: dict, callers: dict, meta: dict,
                  first_check: str | None = None) -> dict:
    rows, areas = [], {}
    for r in routes:
        rc = cells.get(r.key, {})
        sent = {c: v for c, v in rc.items() if v.get("verdict") not in ("SKIP", None)}
        verdict = "SKIP" if r.marks else (worst(v["verdict"] for v in sent.values()) if sent else "NOT-RUN")
        row = {"key": r.key, "area": r.area, "slug": r.slug, "method": r.method, "path": r.path,
               "service": r.service, "tier": r.tier, "dep_auth": r.dep_auth, "gate_in": r.gate_in,
               "marks": r.marks, "why": r.why, "credential": r.credential, "verdict": verdict, "cells": rc}
        if first_check:
            floor = observed_floor(rc)
            row["observed"] = floor
            statuses = [v.get("status") for v in sent.values()]
            if floor in ("signed out", "wrong token"):
                row["finding"] = "OPEN: a caller with no valid credential gets in"
            elif floor:
                row["finding"] = f"TIERING: the inventory says public, the route lets in {floor} and up"
            elif statuses and all(s in (401, 403) for s in statuses):
                row["finding"] = "TIERING: it refused every caller (or the request's own credential is a dummy)"
            elif sent:
                row["finding"] = "UNREAD: no 2xx and no refusal between callers (validation first?); read the code"
        rows.append(row)
        a = areas.setdefault(r.slug or "?", {"area": r.area, "routes": 0, "tested": 0, "gaps": 0,
                                             "too_strict": 0, "server_errors": 0, "no_answer": 0,
                                             "skipped": 0, "skipped_by": {}})
        a["routes"] += 1
        if r.marks:
            a["skipped"] += 1
            for m in r.marks[:1]:
                a["skipped_by"][m] = a["skipped_by"].get(m, 0) + 1
            continue
        if sent:
            a["tested"] += 1
        a["gaps"] += verdict == "OPEN-GAP"
        a["too_strict"] += verdict == "TOO-STRICT"
        a["server_errors"] += verdict == "SERVER-ERROR"
        a["no_answer"] += verdict == "NO-ANSWER"
    return {**meta, "callers": callers, "routes": rows, "areas": areas,
            "verdict_counts": _count(r["verdict"] for r in rows)}


def _count(vals: Iterable[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in vals:
        out[v] = out.get(v, 0) + 1
    return out


def summary_text(results: dict) -> str:
    lines = [f"API matrix @ {results.get('sha', '?')[:10]}, {results.get('generated', '')}",
             f"routes: {len(results['routes'])}; verdicts: "
             + ", ".join(f"{k} {v}" for k, v in sorted(results["verdict_counts"].items()))]
    if results.get("aborted"):
        ab = results["aborted"]
        lines.append(f"STOPPED after {ab['caller']} {ab['after']}: {ab['why']} ({ab['sent']}/{ab['of']} sent)")
    for c, info in results["callers"].items():
        if info.get("available") is False:
            lines.append(f"caller {c}: unavailable ({info.get('why', '')})")
    lines.append("")
    lines.append(f"{'area':40} {'routes':>6} {'tested':>6} {'gaps':>5} {'strict':>6} {'5xx':>4} {'skipped':>8}")
    for slug, a in sorted(results["areas"].items()):
        skip = ", ".join(f"{k} {v}" for k, v in sorted(a["skipped_by"].items()))
        lines.append(f"{slug[:40]:40} {a['routes']:>6} {a['tested']:>6} {a['gaps']:>5} {a['too_strict']:>6} "
                     f"{a['server_errors']:>4} {a['skipped']:>8}" + (f"  ({skip})" if skip else ""))
    first = [r for r in results["routes"] if r.get("finding")]
    if first:
        lines += ["", "First check (inventory tier public, auth areas):"]
        for r in first:
            statuses = ", ".join(f"{c} {v.get('status')}" for c, v in r["cells"].items())
            lines.append(f"- {r['method']} {r['path']}: {r['finding']} [{statuses}]")
    return "\n".join(lines) + "\n"


def fail_items(results: dict) -> dict:
    """Per area card: one summary line and a checklist item per failing
    route (one per failing verdict), ending ``⟦key⟧``."""
    out: dict[str, dict] = {}
    stamp = f"{results.get('generated', '')[:10]} @ {results.get('sha', '?')[:10]}"
    for slug, a in sorted(results["areas"].items()):
        skip = ", ".join(f"{k} {v}" for k, v in sorted(a["skipped_by"].items()))
        out[slug] = {"covers": f"area:{slug}", "area": a["area"], "items": [],
                     "summary": (f"Matrix {stamp}: {a['tested']}/{a['routes']} routes run; "
                                 f"{a['gaps']} open gap, {a['too_strict']} too strict, "
                                 f"{a['server_errors']} server error, {a['no_answer']} no answer; "
                                 f"{a['skipped']} skipped" + (f" ({skip})" if skip else ""))}
    for r in results["routes"]:
        for v in FAIL_VERDICTS:
            bad = [(c, cell) for c, cell in r["cells"].items() if cell.get("verdict") == v]
            if not bad:
                continue
            who = ", ".join(f"{c} {cell.get('status')}" for c, cell in bad)
            tail = f" ⟦{r['key']}⟧"
            text = f"FAIL {v} · {r['method']} {r['path']} · {who} (tier {r['tier']})"
            if len(text) + len(tail) > board_sync.MAX_ITEM:
                text = text[:board_sync.MAX_ITEM - len(tail) - 1] + "…"
            out.setdefault(r["slug"] or "?", {"covers": f"area:{r['slug']}", "items": [], "summary": ""})
            out[r["slug"] or "?"]["items"].append(text + tail)
    return out


# ---------------------------------------------------------------------------


def default_current() -> Path:
    lane = os.environ.get("FT_LANE", "web")
    runs = {"web": "runs", "mobile": "runs-mobile"}.get(lane, f"runs-{lane}")
    return Path(os.environ.get("FT_RUNS_DIR") or (HERE / runs)) / "current.json"


def load_run(path: Path) -> Run:
    try:
        cur = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SystemExit(f"no ft.py run at {path} ({e}): start one with `ft.py up --with-core`") from None
    if not cur.get("core_url") or not cur.get("admin_token"):
        raise SystemExit(f"{path}: the run has no core or no admin bearer; the matrix needs `ft.py up --with-core`")
    return Run(web_url=check_base(cur["web_url"], "the web"), core_url=check_base(cur["core_url"], "the core"),
               admin_token=cur["admin_token"], device_token=cur.get("device_token") or "",
               device_header=cur.get("device_token_header") or DEVICE_TOKEN_HEADER)


def write_outputs(out: Path, results: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "matrix-results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n",
                                             encoding="utf-8", newline="\n")
    (out / "matrix-summary.txt").write_text(summary_text(results), encoding="utf-8", newline="\n")
    (out / "fail-items.json").write_text(json.dumps(fail_items(results), indent=1, ensure_ascii=False) + "\n",
                                         encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None, transport: Transport | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--inventory", type=Path, required=True)
    ap.add_argument("--area", action="append", default=[], help="an area slug (repeatable; default: all)")
    ap.add_argument("--route-filter", help="a regex on the route key or 'METHOD /path'")
    ap.add_argument("--first-check", choices=["auth-public"],
                    help="auth-public: only the routes the inventory tiers public in the auth areas")
    ap.add_argument("--current", type=Path, default=None, help="the ft.py run (default: the lane's current.json)")
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--plan-only", action="store_true", help="list what would be sent and skipped; send nothing")
    ap.add_argument("-o", "--output", type=Path, required=True, help="output folder")
    args = ap.parse_args(argv)
    inv = json.loads(args.inventory.read_text(encoding="utf-8"))
    routes = select(inv.get("items", []), args.area, args.route_filter, args.first_check)
    if not routes:
        raise SystemExit("api_matrix: no route matches")
    meta = {"sha": inv.get("sha", "unknown"),
            "generated": _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat(),
            "first_check": args.first_check, "aborted": None}
    if args.plan_only:
        cells = {r.key: {} for r in routes}
        results = build_results(routes, cells, {c: {"available": None} for c in CALLERS}, meta)
        write_outputs(args.output, results)
        sent = sum(1 for r in routes if not r.marks)
        print(f"api_matrix: plan: {len(routes)} routes, {sent} to send, {len(routes) - sent} skipped "
              f"-> {args.output}", file=sys.stderr)
        return 0
    run = load_run(args.current or default_current())
    m = Matrix(run, transport or urllib_transport(args.timeout),
               log=lambda s: print(s, file=sys.stderr))
    m.setup_callers()
    ok, why = m.credentials_ok()
    if not ok:
        raise SystemExit(f"api_matrix: {why} before the run started")
    done = m.run_all(routes)
    meta["aborted"] = done["aborted"]
    meta["run"] = {"web_url": run.web_url, "core_url": run.core_url}
    results = build_results(routes, done["cells"], m.callers, meta, args.first_check)
    write_outputs(args.output, results)
    c = results["verdict_counts"]
    print(f"api_matrix: {len(routes)} routes: " + ", ".join(f"{k} {v}" for k, v in sorted(c.items()))
          + f" -> {args.output}", file=sys.stderr)
    return 1 if done["aborted"] else 0


if __name__ == "__main__":
    sys.exit(main())
