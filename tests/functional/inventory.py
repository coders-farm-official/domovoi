"""Every testable surface of the code, as one JSON list.

The test boards are kept exhaustive by comparing them against this list
(board_sync.py). Each item has a stable key (``api:GET /api/rooms``,
``setting:rooms``, ``intent:timer.create`` ...), the board it belongs on,
a title, where it is defined (``file:line``, repo-relative) and details a
drafted card can quote.

    python inventory.py [--repo PATH] [--plugin-dir DIR ...]
                        [--kinds web,api,ws,setting,intent,plugin,app]
                        -o inventory.json

Kinds and their boards:

    web (page items), setting  -> web
    api, ws                    -> api      (routes and permissions)
    intent                     -> voice
    plugin                     -> plugin
    app                        -> android / ios

Each api and ws item also carries an ``area`` (its router module, or a
path group for routes defined in the core's main module): the API board
keeps one card per area (see assign_areas and board_sync.py).

Sources (each extractor warns on stderr and goes on when its source moved):

* pages: ``window.DomovoiCore.pages`` in web/static/index.html, the nav
  table and old-route map in web/static/components.jsx, every
  ``useRouteTab('<page>', TABLE, ...)`` in web/static/*.jsx, and the
  Settings groups in web/static/settings.jsx;
* settings: ``SETTINGS_SECTIONS`` and ``SETTINGS_SEARCH_ITEMS`` in
  web/static/settings.jsx;
* api / ws: the web dashboard's and the core's FastAPI apps
  (web.backend.main, domovoi.main), built in a child process with a
  throwaway home and dead database/Ollama addresses (nothing is
  connected); a static scan of the route decorators when that fails;
* intents: the core handler list in domovoi/handlers/__init__.py and each
  handler class (fast paths, tool-schema actions, example phrases);
* plugins: every ``domovoi-plugin.toml`` under plugins/ and each
  ``--plugin-dir`` (pages, handlers, home cards, and the ``FieldSpec``
  settings in the plugin's Python);
* apps: the ``Route`` enum of the Android app and of the iPhone app.

Stdlib only. No network, no database.
"""

from __future__ import annotations

import argparse
import ast
import datetime as _dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - the repo needs 3.11+
    tomllib = None  # type: ignore[assignment]

HERE = Path(__file__).resolve().parent
DEFAULT_REPO = Path(os.environ.get("DOMOVOI_REPO") or HERE.parents[1])

ALL_KINDS = ("web", "api", "ws", "setting", "intent", "plugin", "app")
BOARD_OF_KIND = {"page": "web", "setting": "web", "api": "api", "ws": "api",
                 "intent": "voice", "plugin": "plugin"}
# A dead address for the route worker's environment: the discard port on
# loopback. Importing the apps connects nothing; this makes sure of it.
DEAD_HOST = "127.0.0.1:9"


def warn(msg: str) -> None:
    print(f"inventory: warning: {msg}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Items


class Inventory:
    def __init__(self) -> None:
        self.items: dict[str, dict] = {}

    def add(self, key: str, kind: str, title: str, source: str, details: dict | None = None,
            board: str | None = None) -> None:
        if key in self.items:
            warn(f"duplicate key {key!r} ({source}; first at {self.items[key]['source']}), kept the first")
            return
        self.items[key] = {
            "key": key,
            "kind": kind,
            "board": board or BOARD_OF_KIND[kind],
            "title": title,
            "source": source,
            "details": details or {},
        }

    def sorted(self) -> list[dict]:
        return sorted(self.items.values(), key=lambda it: (it["board"], it["kind"], it["key"]))


def rel(path: Path, repo: Path) -> str:
    try:
        return path.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        # Outside the repo (a --plugin-dir): name it from its parent folder
        # on, never by its absolute path.
        return Path(path.parent.name, path.name).as_posix()


def line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as e:
        warn(f"cannot read {path.name}: {e}")
        return None


# ---------------------------------------------------------------------------
# JS literal helpers (the SPA's tables are plain object/array literals)


def _skip_string(s: str, i: int) -> int:
    q = s[i]
    i += 1
    while i < len(s):
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c == q:
            return i + 1
        if q == "`" and c == "$" and i + 1 < len(s) and s[i + 1] == "{":
            i = _match(s, i + 1)
            continue
        i += 1
    return i


def _match(s: str, i: int) -> int:
    """Index just past the bracket that closes the one at ``s[i]``,
    stepping over strings and comments."""
    pairs = {"[": "]", "{": "}", "(": ")"}
    stack = [pairs[s[i]]]
    i += 1
    while i < len(s) and stack:
        c = s[i]
        if c in "'\"`":
            i = _skip_string(s, i)
            continue
        if s.startswith("//", i):
            j = s.find("\n", i)
            i = len(s) if j < 0 else j
            continue
        if s.startswith("/*", i):
            j = s.find("*/", i + 2)
            i = len(s) if j < 0 else j + 2
            continue
        if c in pairs:
            stack.append(pairs[c])
        elif stack and c == stack[-1]:
            stack.pop()
        i += 1
    return i


def strip_comments(s: str) -> str:
    """``s`` with JS comments blanked (same length, so offsets hold)."""
    out = list(s)
    i = 0
    while i < len(s):
        c = s[i]
        if c in "'\"`":
            i = _skip_string(s, i)
            continue
        if s.startswith("//", i):
            j = s.find("\n", i)
            j = len(s) if j < 0 else j
            out[i:j] = " " * (j - i)
            i = j
            continue
        if s.startswith("/*", i):
            j = s.find("*/", i + 2)
            j = len(s) if j < 0 else j + 2
            out[i:j] = [ch if ch == "\n" else " " for ch in s[i:j]]
            i = j
            continue
        i += 1
    return "".join(out)


def js_const(text: str, name: str) -> tuple[str, int] | None:
    """The literal assigned by ``const NAME = [...]`` / ``{...}``, and its offset."""
    m = re.search(r"\bconst\s+" + re.escape(name) + r"\s*=\s*([\[{])", text)
    if not m:
        return None
    start = m.start(1)
    return text[start:_match(text, start)], start


def js_objects(literal: str) -> list[tuple[str, int]]:
    """The top-level ``{...}`` objects of an array literal, with offsets."""
    body = strip_comments(literal)
    out = []
    i = 1
    while i < len(body) - 1:
        c = body[i]
        if c in "'\"`":
            i = _skip_string(body, i)
            continue
        if c == "{":
            j = _match(body, i)
            out.append((body[i:j], i))
            i = j
            continue
        if c in "[(":
            i = _match(body, i)
            continue
        i += 1
    return out


_JS_STR = r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\""
_JS_PROP = re.compile(r"(?:^|[{,\s])([A-Za-z_]\w*)\s*:\s*(" + _JS_STR + r"|\[[^\]]*\]|true|false|-?\d+)")


def _js_value(raw: str):
    raw = raw.strip()
    if raw in ("true", "false"):
        return raw == "true"
    if raw[:1] in "'\"":
        return raw[1:-1].replace("\\'", "'").replace('\\"', '"')
    if raw[:1] == "[":
        return [_js_value(x) for x in re.findall(_JS_STR, raw)]
    try:
        return int(raw)
    except ValueError:
        return raw


def js_props(obj: str) -> dict:
    """Plain ``key: value`` pairs of a flat object literal (strings, string
    arrays, booleans, integers); nested objects are left out."""
    out: dict = {}
    depth_free = obj[1:-1] if obj.startswith("{") else obj
    for m in _JS_PROP.finditer(depth_free):
        out.setdefault(m.group(1), _js_value(m.group(2)))
    return out


# ---------------------------------------------------------------------------
# Pages and settings (web/static)


def extract_pages(repo: Path, inv: Inventory) -> None:
    static = repo / "web" / "static"
    index = static / "index.html"
    comps = static / "components.jsx"
    text = read(index) if index.exists() else None
    if text is None:
        warn("web/static/index.html not found: no core pages")
        return
    m = re.search(r"window\.DomovoiCore\.pages\s*=\s*\{", text)
    if not m:
        warn("window.DomovoiCore.pages not found in web/static/index.html: no core pages")
        return
    start = m.end() - 1
    block = text[start:_match(text, start)]
    labels: dict[str, str] = {}
    redirects: dict[str, list[str]] = {}
    ctext = read(comps) if comps.exists() else None
    if ctext:
        nav = js_const(ctext, "CORE_NAV_ITEMS")
        if nav:
            for obj, _ in js_objects(nav[0]):
                p = js_props(obj)
                if p.get("route") and p.get("label"):
                    labels[p["route"]] = p["label"]
        else:
            warn("CORE_NAV_ITEMS not found in web/static/components.jsx: page titles from routes")
        tabs = js_const(ctext, "SETTINGS_TAB_ROUTES")
        if tabs:
            for k, v in re.findall(r"([a-z_]+)\s*:\s*(\[[^\]]*\])", tabs[0]):
                redirects[k] = _js_value(v)
        else:
            warn("SETTINGS_TAB_ROUTES not found in web/static/components.jsx")
    else:
        warn("web/static/components.jsx not found: page titles from routes")
    for pm in re.finditer(r"^\s*([a-z_]+)\s*:\s*\(\)\s*=>\s*window\.(\w+)", block, re.M):
        route, comp = pm.group(1), pm.group(2)
        details = {"route": f"#{route}", "component": comp}
        title = f"{labels.get(route) or route.replace('_', ' ').capitalize()} page"
        if route in redirects:
            to = "#settings/" + "/".join(redirects[route])
            details["redirects_to"] = to
            title = f"Old address #{route} opens {to}"
        inv.add(f"page:#{route}", "page", title,
                f"{rel(index, repo)}:{line_of(text, start + pm.start(1))}", details)

    # Tabs a page keeps in its address: useRouteTab('<page>', TABLE, ...).
    for jsx in sorted(static.glob("*.jsx")):
        jtext = read(jsx)
        if not jtext:
            continue
        for um in re.finditer(r"useRouteTab\(\s*'([a-z_-]+)'\s*,\s*([A-Z][A-Z0-9_]*)\s*,", jtext):
            page, table = um.group(1), um.group(2)
            lit = js_const(jtext, table)
            if not lit:
                warn(f"{jsx.name}: tab table {table} for #{page} not found")
                continue
            for obj, off in js_objects(lit[0]):
                p = js_props(obj)
                tab = p.get("slug") or p.get("id")
                if not tab:
                    continue
                inv.add(f"page:#{page}/{tab}", "page",
                        f"{labels.get(page) or page.capitalize()} · {tab} tab",
                        f"{rel(jsx, repo)}:{line_of(jtext, lit[1] + off)}",
                        {"route": f"#{page}/{tab}", "page": f"#{page}"})


def _settings_tables(repo: Path):
    path = repo / "web" / "static" / "settings.jsx"
    text = read(path) if path.exists() else None
    if text is None:
        warn("web/static/settings.jsx not found: no settings")
    return path, text


def extract_settings(repo: Path, inv: Inventory, *, pages: bool, settings: bool) -> None:
    path, text = _settings_tables(repo)
    if text is None:
        return
    src = rel(path, repo)
    group_of: dict[str, dict] = {}
    groups = js_const(text, "SETTINGS_GROUPS")
    if groups:
        for obj, off in js_objects(groups[0]):
            g = js_props(obj)
            if not g.get("id"):
                continue
            for sid in g.get("sections") or []:
                group_of[sid] = g
            if pages:
                inv.add(f"page:#settings/{g['id']}", "page", f"Settings · {g.get('label', g['id'])} group",
                        f"{src}:{line_of(text, groups[1] + off)}",
                        {"route": f"#settings/{g['id']}", "sections": g.get("sections") or [],
                         "aliases": g.get("aliases") or []})
    else:
        warn("SETTINGS_GROUPS not found in web/static/settings.jsx")
    if not settings:
        return
    sections = js_const(text, "SETTINGS_SECTIONS")
    if not sections:
        warn("SETTINGS_SECTIONS not found in web/static/settings.jsx: no setting items")
        return
    for obj, off in js_objects(sections[0]):
        s = js_props(obj)
        if not s.get("id"):
            continue
        g = group_of.get(s["id"]) or {}
        inv.add(f"setting:{s['id']}", "setting", s.get("label") or s["id"],
                f"{src}:{line_of(text, sections[1] + off)}",
                {"route": f"#settings/{s['id']}", "group": g.get("label", ""),
                 "sub": s.get("sub", ""), "words": s.get("words", ""),
                 "aliases": s.get("aliases") or [], "optional": bool(s.get("optional")),
                 "personal": bool(s.get("personal"))})
    marks = js_const(text, "SETTINGS_SEARCH_ITEMS")
    if not marks:
        warn("SETTINGS_SEARCH_ITEMS not found in web/static/settings.jsx")
        return
    for obj, off in js_objects(marks[0]):
        s = js_props(obj)
        if not (s.get("section") and s.get("mark")):
            continue
        g = group_of.get(s["section"]) or {}
        inv.add(f"setting:{s['section']}/{s['mark']}", "setting", s.get("label") or s["mark"],
                f"{src}:{line_of(text, marks[1] + off)}",
                {"route": f"#settings/{s['section']}/{s['mark']}", "section": s["section"],
                 "group": g.get("label", ""), "words": s.get("words", "")})


# ---------------------------------------------------------------------------
# HTTP and websocket routes

ROUTE_APPS = (("web", "web.backend.main"), ("core", "domovoi.main"))

# Gate dependencies by name -> tier. The strongest one on a route wins.
TIER_RANK = ("public", "guest", "read", "member", "admin", "secret")


def tier_of(deps: list[str]) -> str:
    tiers = {"public"}
    for d in deps:
        n = d.rsplit(".", 1)[-1]
        if n.startswith("require_admin"):
            tiers.add("admin")
        elif n in ("require_slot_secret", "require_chat_callback", "require_bridge"):
            tiers.add("secret")
        elif n == "chat_viewer":
            tiers.add("member")
        elif "guest" in n:
            tiers.add("guest")
        elif n.startswith("require_device") or n == "_download_grant":
            tiers.add("read")
    return max(tiers, key=TIER_RANK.index)


# Gates a handler applies in its own body. A route's dependencies are not
# the whole story: many handlers classify the caller themselves
# (``admin_auth.check_admin_request(request)`` then ``raise
# HTTPException(401)``; the phone-grant routes' ``_require_household_token``)
# and a web route that only forwards the caller's credentials to the core
# (``auth_forward_headers``) is gated by the core route it calls. Reading
# the dependencies alone tiered all of those ``public``. handler_facts()
# reads the handler's body (and the same-module helpers it calls, one
# level deep) for those patterns.
_BODY_TIER_CALLS = {"check_admin_request": "admin", "check_device_request": "read"}
_FORWARD_CALLS = {"auth_forward_headers"}
_REFUSALS = (401, 403)


def _func_nodes(tree: ast.AST):
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield n


_BRANCHES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.Match,
             ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _called_names(node: ast.AST, *, always: bool = False) -> list[str]:
    """The names a function body calls (``f(...)`` and ``x.f(...)``), its
    decorators and argument defaults left out. ``always``: only the calls
    every run of the body makes (none under an ``if``, a loop or a
    ``try``: ``if device_id: await require_device_read(request)`` is not a
    gate on the route)."""
    out: list[str] = []

    def visit(n: ast.AST) -> None:
        if isinstance(n, ast.Call):
            f = n.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
            if name and name not in out:
                out.append(name)
        for child in ast.iter_child_nodes(n):
            branch(child)

    def branch(n: ast.AST) -> None:
        if always and isinstance(n, (ast.If, ast.While)):
            visit(n.test)             # the condition itself always runs
        elif always and isinstance(n, (*_BRANCHES, ast.IfExp, ast.BoolOp)):
            return
        else:
            visit(n)

    for stmt in getattr(node, "body", []):
        branch(stmt)
    return out


def _refuses(node: ast.AST) -> bool:
    """Whether a function body answers 401 or 403 itself."""
    for stmt in getattr(node, "body", []):
        for n in ast.walk(stmt):
            if not isinstance(n, ast.Call):
                continue
            for kw in n.keywords:
                if kw.arg == "status_code" and isinstance(kw.value, ast.Constant) and kw.value.value in _REFUSALS:
                    return True
            f = n.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
            if (name.endswith("HTTPException") and n.args and isinstance(n.args[0], ast.Constant)
                    and n.args[0].value in _REFUSALS):
                return True
    return False


def _core_paths(node: ast.AST) -> list[str]:
    """The core paths (``/v1/...``) a handler names, an f-string's
    placeholders as ``{}``, any query string dropped."""
    out: list[str] = []
    inner: set[int] = set()
    texts: list[str] = []
    for stmt in getattr(node, "body", []):
        for n in ast.walk(stmt):
            if isinstance(n, ast.JoinedStr):
                parts = []
                for v in n.values:
                    inner.add(id(v))
                    parts.append(v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else "{}")
                texts.append("".join(parts))
    for stmt in getattr(node, "body", []):
        for n in ast.walk(stmt):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in inner:
                texts.append(n.value)
    for t in texts:
        i = t.find("/v1/")
        if i < 0:
            continue
        p = t[i:].split("?", 1)[0]
        if p and p not in out and not any(c.isspace() for c in p):
            out.append(p)
    return out


class _Facts:
    """Parsed route modules, by repo-relative file: each one's top-level
    functions and every function by its first line (``def`` or first
    decorator, so a built app's ``co_firstlineno`` finds it too)."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo
        self._mods: dict[str, tuple[dict, dict] | None] = {}

    def _mod(self, file: str) -> tuple[dict, dict] | None:
        if file not in self._mods:
            text = read(self.repo / file) if file and not file.startswith("<") else None
            try:
                tree = ast.parse(text) if text else None
            except SyntaxError:
                tree = None
            if tree is None:
                self._mods[file] = None
            else:
                top = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
                by_line: dict[int, ast.AST] = {}
                for n in _func_nodes(tree):
                    by_line.setdefault(n.lineno, n)
                    if n.decorator_list:
                        by_line.setdefault(min(d.lineno for d in n.decorator_list), n)
                self._mods[file] = (top, by_line)
        return self._mods[file]

    def handler(self, source: str) -> dict:
        """What the handler at ``source`` (``file:line``) does about its
        caller: ``tier`` (the strongest gate its body applies, or None),
        ``gates`` (their names), ``forwards`` (it hands the caller's
        credentials on to the core) and ``core_paths``."""
        out = {"tier": None, "gates": [], "forwards": False, "core_paths": []}
        file, _, line = source.rpartition(":")
        mod = self._mod(file) if line.isdigit() else None
        node = mod[1].get(int(line)) if mod else None
        if node is None:
            return out
        top = mod[0]
        names = _called_names(node)
        always = _called_names(node, always=True)
        # Who applies a gate on every call: the body itself (when it answers
        # 401/403), and each same-module helper it always calls that does.
        gating: list[tuple[str, list[str]]] = []
        if _refuses(node):
            gating.append(("", always))
        helper_names: list[str] = []
        for n in names:
            h = top.get(n)
            if h is None or h is node:
                continue
            helper_names += _called_names(h)
            if n in always and _refuses(h):
                gating.append((n, _called_names(h, always=True)))
        tiers = {"public"}
        gates: list[str] = []
        for n in always:
            if n.startswith("require_") and tier_of([n]) != "public":
                tiers.add(tier_of([n]))
                gates.append(n)
        for helper, called in gating:
            for n in called:
                if n in _BODY_TIER_CALLS:
                    tiers.add(_BODY_TIER_CALLS[n])
                    gates.append(helper or n)
        tier = max(tiers, key=TIER_RANK.index)
        out["tier"] = None if tier == "public" else tier
        out["gates"] = sorted(set(gates))
        out["forwards"] = any(n in _FORWARD_CALLS for n in names + helper_names)
        out["core_paths"] = _core_paths(node)
        return out


def _path_matches(template: str, path: str) -> bool:
    """``/v1/plugins/{}/enable`` (a handler's f-string) against a core
    route path ``/v1/plugins/{slug}/enable``: a placeholder on either side
    matches any one segment (``{x:path}`` the rest)."""
    a, b = template.strip("/").split("/"), path.strip("/").split("/")
    for i, seg in enumerate(b):
        if seg.startswith("{") and seg.endswith(":path}"):
            return len(a) >= i + 1
        if i >= len(a):
            return False
        if a[i] == seg or "{" in a[i] or (seg.startswith("{") and seg.endswith("}")):
            continue
        return False
    return len(a) == len(b)


def gate_names(deps: list[str]) -> list[str]:
    keep = []
    for d in deps:
        n = d.rsplit(".", 1)[-1]
        if (n.startswith("require_") or n in ("chat_viewer", "_download_grant", "refuse_shared_screen")
                or n.startswith("_require")):
            keep.append(n)
    return sorted(set(keep))


_FRAME_RES = (
    re.compile(r"""["']type["']\s*:\s*["']([a-z][a-z0-9_.-]*)["']"""),
    re.compile(r"""\b(?:type|kind|msg_type|mtype|frame_type)["')\]]*\s*==\s*["']([a-z][a-z0-9_.-]*)["']"""),
)


def _ws_frames(fn) -> list[str]:
    """Frame types a websocket endpoint names: in its own source and in
    the session classes it hands the socket to (``Session(ws, ...)``)."""
    import inspect

    bodies = []
    try:
        src = inspect.getsource(fn)
    except (OSError, TypeError):
        return []
    bodies.append(src)
    for name in set(re.findall(r"\b([A-Z]\w+)\(\s*ws\b", src)):
        obj = getattr(fn, "__globals__", {}).get(name)
        if isinstance(obj, type):
            try:
                bodies.append(inspect.getsource(obj))
            except (OSError, TypeError):
                pass
    found: set[str] = set()
    for body in bodies:
        for rx in _FRAME_RES:
            found |= set(rx.findall(body))
    # ASGI's own message types are not frames.
    return sorted(f for f in found if not f.startswith("websocket."))


def _dep_names(dependant) -> list[str]:
    """Every dependency callable under a route, by qualified name."""
    out: list[str] = []
    for sub in getattr(dependant, "dependencies", []) or []:
        c = sub.call
        out.append(getattr(c, "__qualname__", None) or type(c).__name__)
        out += _dep_names(sub)
    return out


def _route_worker(repo: Path, out: Path) -> int:
    """Child process: build both apps, write their routes as JSON."""
    import inspect

    sys.path.insert(0, str(repo))
    os.chdir(repo)
    found: dict[str, list] = {}
    errors: dict[str, str] = {}
    for app_name, mod_name in ROUTE_APPS:
        try:
            import importlib

            mod = importlib.import_module(mod_name)
            app = mod.app
        except Exception as e:  # noqa: BLE001 - reported to the parent
            errors[app_name] = f"{type(e).__name__}: {e}"
            continue
        rows = []
        for r in app.routes:
            cls = type(r).__name__
            path = getattr(r, "path", None)
            if not path or cls == "Mount":
                continue
            fn = getattr(r, "endpoint", None)
            src = ""
            doc = ""
            frames: list[str] = []
            if fn is not None:
                fn = inspect.unwrap(fn)
                code = getattr(fn, "__code__", None)
                try:
                    f = Path(inspect.getsourcefile(fn) or "")
                    src = f"{f.resolve().relative_to(repo.resolve()).as_posix()}:{code.co_firstlineno if code else 1}"
                except (TypeError, ValueError, OSError):
                    src = f"<{getattr(fn, '__module__', '?')}>"
                doc = (inspect.getdoc(fn) or "").strip().split("\n", 1)[0][:160]
                if "WebSocket" in cls:
                    frames = _ws_frames(fn)
            deps = _dep_names(getattr(r, "dependant", None))
            methods = sorted(set(getattr(r, "methods", None) or []) - {"HEAD", "OPTIONS"})
            rows.append({"class": cls, "path": path, "methods": methods, "deps": deps,
                         "source": src, "doc": doc, "frames": frames,
                         "ws": "WebSocket" in cls})
        found[app_name] = rows
    out.write_text(json.dumps({"apps": found, "errors": errors}), encoding="utf-8")
    return 0


def _routes_from_import(repo: Path) -> dict | None:
    with tempfile.TemporaryDirectory(prefix="inventory-") as tmp:
        home = Path(tmp) / "home"
        (home / ".domovoi").mkdir(parents=True)
        out = Path(tmp) / "routes.json"
        env = dict(os.environ)
        env.update({
            "HOME": str(home), "USERPROFILE": str(home), "DOMOVOI_HOME": str(home / ".domovoi"),
            "DATABASE_URL": f"postgresql+asyncpg://x:x@{DEAD_HOST}/inventory_dead",
            "TEST_DATABASE_URL": f"postgresql+asyncpg://x:x@{DEAD_HOST}/inventory_dead_test",
            "OLLAMA_URL": f"http://{DEAD_HOST}", "PYTHONDONTWRITEBYTECODE": "1",
        })
        try:
            proc = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--route-worker", str(out),
                 "--repo", str(repo)],
                cwd=str(repo), env=env, capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.TimeoutExpired) as e:
            warn(f"route worker failed to run: {e}")
            return None
        if proc.returncode != 0 or not out.exists():
            tail = (proc.stderr or "").strip().splitlines()[-3:]
            warn(f"route worker exited {proc.returncode}: {' | '.join(tail)}")
            return None
        data = json.loads(out.read_text(encoding="utf-8"))
    for app_name, err in data.get("errors", {}).items():
        warn(f"could not build the {app_name} app ({err}); its routes come from a static scan")
    return data


# Static fallback: the route decorators, read without importing.
_ROUTE_FILES = {"web": ("web/backend/*.py", "web/backend/api/*.py", "web/backend/collab/*.py"),
                "core": ("domovoi/*.py", "domovoi/*/*routes*.py", "domovoi/*/api*.py")}
_VERBS = {"get", "post", "put", "patch", "delete", "websocket", "api_route"}


def _names_in(node: ast.AST) -> set[str]:
    out = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            out.add(n.id)
        elif isinstance(n, ast.Attribute):
            out.add(n.attr)
    return out


def _expand(names: set[str], consts: dict[str, ast.AST], depth: int = 0) -> set[str]:
    """``names`` plus the names inside the module constants they refer to
    (``READ = [Depends(require_device_read)]``)."""
    out = set(names)
    if depth < 3:
        for n in names:
            if n in consts:
                out |= _expand(_names_in(consts[n]), consts, depth + 1)
    return out


def static_routes(repo: Path, app_name: str) -> list[dict]:
    rows = []
    for pattern in _ROUTE_FILES[app_name]:
        for path in sorted(repo.glob(pattern)):
            if "tests" in path.parts:
                continue
            text = read(path)
            if not text or ("APIRouter" not in text and "FastAPI(" not in text):
                continue
            try:
                tree = ast.parse(text)
            except SyntaxError as e:
                warn(f"{rel(path, repo)}: {e}")
                continue
            consts: dict[str, ast.AST] = {}
            prefixes: dict[str, str] = {}
            router_deps: dict[str, set[str]] = {}
            for node in tree.body:
                if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                    name = node.targets[0].id
                    consts[name] = node.value
                    v = node.value
                    if isinstance(v, ast.Call) and getattr(v.func, "id", getattr(v.func, "attr", "")) == "APIRouter":
                        for kw in v.keywords:
                            if kw.arg == "prefix" and isinstance(kw.value, ast.Constant):
                                prefixes[name] = str(kw.value.value)
                            if kw.arg == "dependencies":
                                router_deps[name] = _names_in(kw.value)

            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for dec in node.decorator_list:
                    if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                            and dec.func.attr in _VERBS and isinstance(dec.func.value, ast.Name)
                            and dec.args and isinstance(dec.args[0], ast.Constant)):
                        continue
                    owner = dec.func.value.id
                    rpath = prefixes.get(owner, "") + str(dec.args[0].value)
                    names = _names_in(dec) | router_deps.get(owner, set())
                    for d in node.args.defaults + node.args.kw_defaults:
                        if d is not None:
                            names |= _names_in(d)
                    deps = sorted(_expand(names, consts))
                    verb = dec.func.attr
                    methods = [] if verb == "websocket" else (
                        [verb.upper()] if verb != "api_route" else ["GET"])
                    doc = (ast.get_docstring(node) or "").strip().split("\n", 1)[0][:160]
                    rows.append({"class": "static", "path": rpath, "methods": methods, "deps": deps,
                                 "source": f"{rel(path, repo)}:{node.lineno}", "doc": doc,
                                 "frames": [], "ws": verb == "websocket", "static": True})
    return rows


def route_tiers(repo: Path, rows_by_app: dict[str, list[dict]]) -> dict[str, list[tuple[str, dict]]]:
    """Each route's tier: the strongest of its dependency gates
    (``dep_auth``), the gates its handler applies in its body, and — for a
    web route that forwards the caller's credentials to the core — the
    tier of the core route it calls. ``gate_in`` says which one set it:
    ``dependency``, ``handler``, ``core`` or ``none`` (public). The order
    matters to a caller-matrix run: a dependency refuses before FastAPI
    validates the path, query and body (a 404/422 then means the caller
    got past it); a handler or the core refuses after."""
    facts = _Facts(repo)
    out: dict[str, list[tuple[str, dict]]] = {}
    core_tiers: list[tuple[str, list[str], str]] = []
    for app_name in ("core", "web"):
        res = []
        for row in rows_by_app.get(app_name) or []:
            dep = tier_of(row["deps"])
            info = facts.handler(row.get("source") or "")
            tier, gate_in, gates = dep, ("dependency" if dep != "public" else "none"), []
            body = info["tier"]
            if body and TIER_RANK.index(body) > TIER_RANK.index(tier):
                tier, gate_in = body, "handler"
            if body:
                gates += [f"handler:{g}" for g in info["gates"]]
            if app_name == "web" and info["forwards"]:
                methods = set(row["methods"] or ["GET"])
                for cp in info["core_paths"]:
                    hits = [(m, t) for path, ms, t in core_tiers for m in ms or ["GET"]
                            if _path_matches(cp, path)]
                    same = [t for m, t in hits if m in methods] or [t for _m, t in hits]
                    if not same:
                        continue
                    ct = max(same, key=TIER_RANK.index)
                    gates.append(f"core:{cp}")
                    if TIER_RANK.index(ct) > TIER_RANK.index(tier):
                        tier, gate_in = ct, "core"
            if app_name == "core" and not row.get("ws"):
                core_tiers.append((row["path"], row["methods"] or [], tier))
            res.append((tier, {"dep_auth": dep, "gate_in": gate_in, "gates": gates}))
        out[app_name] = res
    return out


def extract_routes(repo: Path, inv: Inventory, *, api: bool, ws: bool, use_import: bool = True) -> None:
    data = _routes_from_import(repo) if use_import else None
    apps = (data or {}).get("apps", {})
    rows_by_app: dict[str, list[dict]] = {}
    for app_name, _mod in ROUTE_APPS:
        rows = apps.get(app_name)
        how = "import"
        if not rows:
            # No rows at all (the app could not be built, or it was built
            # with no routes on it): never silently drop a whole service.
            if use_import:
                why = "the worker did not run" if data is None else (
                    "the app was not built" if rows is None else "the built app had no routes")
                warn(f"{app_name} routes: {why}; falling back to a static scan of the route decorators")
            rows = static_routes(repo, app_name)
            how = "static scan"
            if not rows:
                warn(f"{app_name} routes: the static scan found none")
        if how == "import":
            # A built app can come up short (CI built the web app with 7
            # routes where the decorators declare ~680). Never trust a short
            # import: add every statically declared route the import lacks.
            have = {(r["path"], tuple(r["methods"] or []), r["ws"]) for r in rows}
            static = static_routes(repo, app_name)
            extra = [r for r in static
                     if (r["path"], tuple(r["methods"] or []), r["ws"]) not in have]
            if len(extra) > max(5, len(rows) // 10):
                sample = ", ".join(sorted({r["path"] for r in rows})[:10])
                warn(f"{app_name} routes: the built app had {len(rows)} routes but the "
                     f"decorators declare {len(static)}; adding {len(extra)} from the static scan "
                     f"(built app's paths: {sample})")
                rows = rows + extra
                how = "import + static scan"
        print(f"inventory: {app_name} routes: {len(rows)} ({how})", file=sys.stderr)
        rows_by_app[app_name] = rows
    tiered = route_tiers(repo, rows_by_app)
    for app_name, _mod in ROUTE_APPS:
        rows = rows_by_app.get(app_name) or []
        prefix = "" if app_name == "web" else "core:"
        service = "web dashboard" if app_name == "web" else "core"
        for row, (tier, info) in zip(rows, tiered[app_name]):
            details = {"service": service, "path": row["path"], "auth": tier,
                       "gates": sorted(set(gate_names(row["deps"])) | set(info["gates"])),
                       "doc": row.get("doc", ""),
                       "dep_auth": info["dep_auth"], "gate_in": info["gate_in"]}
            if row.get("static"):
                details["static_scan"] = True
            if row["ws"]:
                if not ws:
                    continue
                details["frames"] = row.get("frames") or []
                if tier == "public":
                    # A socket checks its caller in the handler (no gate
                    # dependency on the route): the card reads the code.
                    details["auth"] = "handler"
                inv.add(f"ws:{prefix}{row['path']}", "ws", f"WS {row['path']} ({service})",
                        row["source"], details)
                continue
            if not api:
                continue
            for method in row["methods"] or ["GET"]:
                d = dict(details, method=method)
                inv.add(f"api:{prefix}{method} {row['path']}", "api", f"{method} {row['path']} ({service})",
                        row["source"], d)


# Areas: the API board groups its routes, one card per router or area.
# A route's area is the router module it is defined in (web/backend/api/
# rooms.py -> ``rooms``; a generic module name such as ``routes.py`` takes
# its folder's). Routes defined in one of PATH_GROUPED_SOURCES group by
# their first two path segments after /v1/ (``core:admin/library``); a
# path group under MIN_PATH_AREA routes folds into its first segment, and
# a first segment still under it into ``core:other``. An area over
# MAX_AREA routes splits by its next path segment (a part of at least
# MIN_SPLIT routes becomes its own area). Core areas start ``core:``.
PATH_GROUPED_SOURCES = {"domovoi/main.py"}
MAX_AREA = 40
MIN_PATH_AREA = 3
MIN_SPLIT = 5
_GENERIC_MODULES = {"routes", "api", "__init__", "router"}
_WORD_SEG = re.compile(r"[a-z][a-z0-9_-]*")


def _route_segs(path: str) -> list[str]:
    segs = [s for s in path.split("/") if s]
    while segs and segs[0] in ("api", "v1", "ws"):
        segs = segs[1:]
    return segs


def _norm(s: str) -> str:
    return s.replace("-", "_").lower()


def _nice(name: str) -> str:
    return name.replace("_", " ").replace("-", " ").strip().capitalize() or name


def _base_area(item: dict) -> tuple[str, str] | None:
    """(area, title) from the route's module; None for a path-grouped route."""
    core = item["key"].startswith(("api:core:", "ws:core:"))
    src = item["source"].split(":", 1)[0]
    if src in PATH_GROUPED_SOURCES:
        return None
    if src.startswith("<"):
        # FastAPI's own pages (/docs, /redoc, /openapi.json).
        name, title = "docs", "API docs"
    else:
        parts = src.split("/")
        stem = parts[-1].rsplit(".", 1)[0]
        if stem in _GENERIC_MODULES and len(parts) > 1:
            stem = parts[-2]
        stem = re.sub(r"_routes$", "", stem)
        name = stem
        title = "Web app" if (stem == "main" and not core) else _nice(stem)
    return (f"core:{name}", f"Core · {title}") if core else (name, title)


def _split_area(name: str, title: str, items: list[dict], k: int = 1) -> list[tuple[str, str, list[dict]]]:
    """``items`` as one area, or split by path segment ``k`` while over MAX_AREA."""
    if len(items) <= MAX_AREA or k > 8:
        return [(name, title, items)]
    subs: dict[tuple, list[dict]] = {}
    for it in items:
        subs.setdefault(tuple(_route_segs((it.get("details") or {}).get("path", ""))[:k]), []).append(it)
    last = _norm(name.split(":")[-1].split("/")[-1])
    out: list[tuple[str, str, list[dict]]] = []
    rest: list[dict] = []
    for key, its in sorted(subs.items()):
        seg = key[-1] if key else ""
        if len(subs) == 1 or (seg and _norm(seg) == last):
            out += _split_area(name, title, its, k + 1)       # the area's own segment: go deeper
        elif seg and len(its) >= MIN_SPLIT:
            out += _split_area(f"{name}/{seg}", f"{title} · {seg}", its, k + 1)
        else:
            rest += its
    if rest:
        out.append((name, title, rest))
    merged: dict[str, tuple[str, list[dict]]] = {}
    for n, t, its in out:
        merged.setdefault(n, (t, []))[1].extend(its)
    return [(n, t, its) for n, (t, its) in merged.items()]


def assign_areas(inv: Inventory) -> dict[str, int]:
    """Set ``area`` (and ``details.area`` / ``details.area_title``) on
    every api and ws item. Returns routes per area."""
    routes = [it for it in inv.items.values() if it["kind"] in ("api", "ws")]
    groups: dict[str, tuple[str, list[dict]]] = {}

    def put(name: str, title: str, its: list[dict]) -> None:
        groups.setdefault(name, (title, []))[1].extend(its)

    by_path: dict[tuple[str, ...], list[dict]] = {}
    for it in routes:
        base = _base_area(it)
        if base:
            put(base[0], base[1], [it])
            continue
        segs = [s for s in _route_segs((it.get("details") or {}).get("path", "")) if _WORD_SEG.fullmatch(s)]
        by_path.setdefault(tuple(segs[:2]), []).append(it)
    firsts: dict[tuple[str, ...], list[dict]] = {}
    has_parts: set[str] = set()
    for key, its in sorted(by_path.items()):
        if len(key) == 2 and len(its) >= MIN_PATH_AREA:
            put(f"core:{key[0]}/{key[1]}", f"Core · {key[0]}/{key[1]}", its)
            has_parts.add(key[0])
        else:
            firsts.setdefault(key[:1], []).extend(its)
    for key, its in sorted(firsts.items()):
        if key and len(its) >= MIN_PATH_AREA:
            put(f"core:{key[0]}", f"Core · {key[0]}" + (" (other)" if key[0] in has_parts else ""), its)
        else:
            put("core:other", "Core · other routes", its)

    counts: dict[str, int] = {}
    for name, (title, its) in sorted(groups.items()):
        for sub, sub_title, sub_its in _split_area(name, title, its):
            counts[sub] = len(sub_its)
            for it in sub_its:
                it["area"] = sub
                it["details"]["area"] = sub
                it["details"]["area_title"] = sub_title
    return counts


# ---------------------------------------------------------------------------
# Voice intents (core handlers)


def _action_name(method: str) -> str:
    n = method.lstrip("_")
    n = re.sub(r"_?from_match$", "", n)
    n = re.sub(r"^from_", "", n)
    return n or "default"


def _class_strings(cls: ast.ClassDef, attr: str) -> list[str]:
    for node in cls.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == attr for t in node.targets):
            try:
                val = ast.literal_eval(node.value)
            except ValueError:
                return []
            if isinstance(val, str):
                return [val]
            if isinstance(val, (list, tuple)):
                return [str(x) for x in val if isinstance(x, str)]
    return []


def _tool_actions(cls: ast.ClassDef) -> list[str]:
    out: list[str] = []
    for node in ast.walk(cls):
        if not isinstance(node, ast.Dict):
            continue
        for k, v in zip(node.keys, node.values):
            if isinstance(k, ast.Constant) and k.value == "action" and isinstance(v, ast.Dict):
                for k2, v2 in zip(v.keys, v.values):
                    if isinstance(k2, ast.Constant) and k2.value == "enum":
                        try:
                            out += [str(x) for x in ast.literal_eval(v2)]
                        except ValueError:
                            pass
    return out


def _fast_path_methods(cls: ast.ClassDef) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []

    def target(node: ast.AST) -> str | None:
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in (cls.name, "self"):
            return node.attr
        return None

    for node in ast.walk(cls):
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "FastPath":
            if len(node.args) >= 2 and (t := target(node.args[1])):
                out.append((t, node.lineno))
        elif isinstance(node, ast.Tuple) and len(node.elts) >= 2 and (t := target(node.elts[1])):
            out.append((t, node.lineno))
    return out


def extract_intents(repo: Path, inv: Inventory) -> None:
    hdir = repo / "domovoi" / "handlers"
    init = hdir / "__init__.py"
    text = read(init) if init.exists() else None
    if text is None:
        warn("domovoi/handlers/__init__.py not found: no intents")
        return
    m = re.search(r"_CORE_HANDLERS[^=]*=\s*\[", text)
    if not m:
        warn("_CORE_HANDLERS not found in domovoi/handlers/__init__.py: no intents")
        return
    listed = re.findall(r"\b([A-Z]\w*Handler)\(\)", text[m.end():_match(text, m.end() - 1)])
    classes: dict[str, tuple[Path, ast.ClassDef]] = {}
    for py in sorted(hdir.rglob("*.py")):
        src = read(py)
        if not src:
            continue
        try:
            tree = ast.parse(src)
        except SyntaxError as e:
            warn(f"{rel(py, repo)}: {e}")
            continue
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                classes.setdefault(node.name, (py, node))
    for cname in listed:
        if cname not in classes:
            warn(f"handler class {cname} is registered but not found under domovoi/handlers")
            continue
        py, cls = classes[cname]
        names = _class_strings(cls, "name")
        if not names:
            warn(f"{cname}: no `name` attribute, skipped")
            continue
        hname = names[0]
        samples = _class_strings(cls, "example_phrases")
        label = ""
        for node in ast.walk(cls):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "HandlerDisplay":
                for kw in node.keywords:
                    if kw.arg == "label" and isinstance(kw.value, ast.Constant):
                        label = str(kw.value.value)
        actions: dict[str, dict] = {}
        for meth, lineno in _fast_path_methods(cls):
            a = actions.setdefault(_action_name(meth), {"fast_paths": [], "tool": False, "line": lineno})
            if meth not in a["fast_paths"]:
                a["fast_paths"].append(meth)
        for act in _tool_actions(cls):
            a = actions.setdefault(act, {"fast_paths": [], "tool": False, "line": cls.lineno})
            a["tool"] = True
        if not actions:
            actions["execute"] = {"fast_paths": [], "tool": False, "line": cls.lineno}
        for act, a in sorted(actions.items()):
            inv.add(f"intent:{hname}.{act}", "intent",
                    f"{label or hname}: {act.replace('_', ' ')}",
                    f"{rel(py, repo)}:{a['line']}",
                    {"handler": hname, "class": cname, "action": act, "fast_paths": a["fast_paths"],
                     "tool_action": a["tool"], "samples": samples})


# ---------------------------------------------------------------------------
# Plugins


def _toml_at(text: str, key: str, value: str) -> int:
    """The line of ``key = "value"`` in a manifest (1 when not found)."""
    m = re.search(r"^\s*" + re.escape(key) + r"\s*=\s*[\"']" + re.escape(value) + r"[\"']", text, re.M)
    return line_of(text, m.start()) if m else 1


def plugin_dirs(repo: Path, extra: list[Path]) -> list[Path]:
    out: list[Path] = []
    base = repo / "plugins"
    if base.is_dir():
        out += sorted(p for p in base.iterdir() if (p / "domovoi-plugin.toml").is_file())
    else:
        warn("plugins/ not found in the repo")
    for d in extra:
        if (d / "domovoi-plugin.toml").is_file():
            out.append(d)
        elif d.is_dir():
            found = sorted(p for p in d.iterdir() if (p / "domovoi-plugin.toml").is_file())
            if not found:
                warn(f"--plugin-dir {d.name}: no domovoi-plugin.toml in it or its folders")
            out += found
        else:
            warn(f"--plugin-dir {d.name}: not a folder")
    return out


def _fieldspecs(pdir: Path, repo: Path) -> list[tuple[dict, str]]:
    out = []
    for py in sorted(pdir.rglob("*.py")):
        if "tests" in py.relative_to(pdir).parts:
            continue
        text = read(py)
        if not text or "FieldSpec(" not in text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError as e:
            warn(f"{rel(py, repo)}: {e}")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "FieldSpec":
                kw = {}
                for k in node.keywords:
                    if k.arg and isinstance(k.value, ast.Constant):
                        kw[k.arg] = k.value.value
                if "name" not in kw and node.args and isinstance(node.args[0], ast.Constant):
                    kw["name"] = node.args[0].value
                if kw.get("name"):
                    out.append((kw, f"{rel(py, repo)}:{node.lineno}"))
    return out


def extract_plugins(repo: Path, inv: Inventory, extra: list[Path]) -> None:
    if tomllib is None:
        warn("tomllib unavailable (Python < 3.11): no plugin items")
        return
    for pdir in plugin_dirs(repo, extra):
        mpath = pdir / "domovoi-plugin.toml"
        text = read(mpath)
        if text is None:
            continue
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            warn(f"{rel(mpath, repo)}: {e}")
            continue
        plugin = data.get("plugin") or {}
        slug = plugin.get("slug")
        if not slug:
            warn(f"{rel(mpath, repo)}: no plugin.slug, skipped")
            continue
        src = rel(mpath, repo)
        name = plugin.get("name") or slug
        web = data.get("web") or {}
        for page in web.get("pages") or []:
            route = page.get("route")
            if not route:
                continue
            inv.add(f"plugin:{slug}:page:{route}", "plugin", f"{name} · {page.get('nav_label') or route} page",
                    f"{src}:{_toml_at(text, 'route', route)}",
                    {"slug": slug, "plugin": name, "part": "page", "route": f"#{route}",
                     "component": page.get("page", ""), "nav_group": page.get("nav_group", "")})
        for card in web.get("home_cards") or []:
            cid = card.get("id")
            if not cid:
                continue
            inv.add(f"plugin:{slug}:home-card:{cid}", "plugin", f"{name} · home card {card.get('title') or cid}",
                    f"{src}:{_toml_at(text, 'id', cid)}",
                    {"slug": slug, "plugin": name, "part": "home-card", "id": cid,
                     "component": card.get("component", ""), "default_on": card.get("default_on")})
        for h in data.get("handlers") or []:
            hname = h.get("name")
            if not hname:
                continue
            inv.add(f"plugin:{slug}:handler:{hname}", "plugin", f"{name} · voice handler {h.get('label') or hname}",
                    f"{src}:{_toml_at(text, 'name', hname)}",
                    {"slug": slug, "plugin": name, "part": "handler", "handler": hname,
                     "band": h.get("band"), "samples": list(h.get("corpus") or [])[:12],
                     "requires_network": h.get("requires_network", ""),
                     "chat_exposed": h.get("chat_exposed")})
        for kw, fsrc in _fieldspecs(pdir, repo):
            inv.add(f"plugin:{slug}:setting:{kw['name']}", "plugin",
                    f"{name} · setting {kw.get('label') or kw['name']}", fsrc,
                    {"slug": slug, "plugin": name, "part": "setting", "field": kw["name"],
                     "label": kw.get("label", ""), "help": kw.get("help", ""), "group": kw.get("group", ""),
                     "kind": kw.get("kind", "text"), "tier": kw.get("tier", "hot")})


# ---------------------------------------------------------------------------
# Phone apps


def extract_android(repo: Path, inv: Inventory) -> None:
    cands = [p for p in sorted((repo / "android").rglob("Routes.kt")) if "src/main" in p.as_posix()]
    for path in cands:
        text = read(path) or ""
        m = re.search(r"enum class Route\([^)]*\)\s*\{", text)
        if not m:
            continue
        body = text[m.end() - 1:_match(text, m.end() - 1)]
        body = body.split(";", 1)[0]
        clean = strip_comments(body)
        for em in re.finditer(r"^\s*([A-Z]\w*)\(\s*\"([^\"]*)\"", clean, re.M):
            name, label = em.group(1), em.group(2)
            inv.add(f"app:android:{name.lower()}", "app", f"Android · {label}",
                    f"{rel(path, repo)}:{line_of(text, m.end() - 1 + em.start(1))}",
                    {"platform": "android", "route": name, "label": label}, board="android")
        return
    warn("android: `enum class Route` (ui/shell/Routes.kt) not found: no Android screens")


def extract_ios(repo: Path, inv: Inventory) -> None:
    for path in sorted((repo / "ios").rglob("Route.swift")):
        text = read(path) or ""
        m = re.search(r"enum Route\s*:[^{]*\{", text)
        if not m:
            continue
        body = text[m.end() - 1:_match(text, m.end() - 1)]
        cut = re.search(r"^\s*(public\s+)?(var|func|static)\b", body, re.M)
        body = body[:cut.start()] if cut else body
        for cm in re.finditer(r"^\s*case\s+(\w+)\s*=\s*\"(\w+)\"", body, re.M):
            case, raw = cm.group(1), cm.group(2)
            inv.add(f"app:ios:{raw.lower()}", "app", f"iPhone · {raw}",
                    f"{rel(path, repo)}:{line_of(text, m.end() - 1 + cm.start(1))}",
                    {"platform": "ios", "route": raw, "case": case}, board="ios")
        return
    warn("ios: `enum Route` (DomovoiKit Route.swift) not found: no iPhone screens")


# ---------------------------------------------------------------------------


def git_sha(repo: Path) -> str:
    try:
        out = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                             text=True, timeout=30)
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def build(repo: Path, kinds: set[str], plugin_extra: list[Path], *, use_import: bool = True) -> dict:
    inv = Inventory()
    if "web" in kinds or "page" in kinds:
        extract_pages(repo, inv)
    if kinds & {"web", "page", "setting"}:
        extract_settings(repo, inv, pages=bool(kinds & {"web", "page"}), settings="setting" in kinds)
    if kinds & {"api", "ws"}:
        extract_routes(repo, inv, api="api" in kinds, ws="ws" in kinds, use_import=use_import)
        areas = assign_areas(inv)
        if areas:
            big = max(areas.items(), key=lambda kv: kv[1])
            print(f"inventory: {len(areas)} api areas (largest {big[0]}: {big[1]} routes)", file=sys.stderr)
    if "intent" in kinds:
        extract_intents(repo, inv)
    if "plugin" in kinds:
        extract_plugins(repo, inv, plugin_extra)
    if "app" in kinds:
        extract_android(repo, inv)
        extract_ios(repo, inv)
    return {
        "sha": git_sha(repo),
        "generated": _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat(),
        "items": inv.sorted(),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--repo", type=Path, default=DEFAULT_REPO, help="Domovoi checkout (default: this one)")
    ap.add_argument("--plugin-dir", type=Path, action="append", default=[],
                    help="a plugin folder, or a folder of plugin folders (repeatable)")
    ap.add_argument("--kinds", default=",".join(ALL_KINDS),
                    help=f"comma list of {','.join(ALL_KINDS)} (default: all)")
    ap.add_argument("--static-routes", action="store_true",
                    help="read routes from their decorators instead of building the apps")
    ap.add_argument("-o", "--output", type=Path, help="write JSON here (default: stdout)")
    ap.add_argument("--route-worker", type=Path, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    repo = args.repo.resolve()
    if args.route_worker:
        return _route_worker(repo, args.route_worker)
    kinds = {k.strip() for k in args.kinds.split(",") if k.strip()}
    unknown = kinds - set(ALL_KINDS) - {"page"}
    if unknown:
        ap.error(f"unknown kinds: {', '.join(sorted(unknown))}")
    result = build(repo, kinds, args.plugin_dir, use_import=not args.static_routes)
    text = json.dumps(result, indent=1, ensure_ascii=False) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8", newline="\n")
        counts: dict[str, int] = {}
        for it in result["items"]:
            counts[it["kind"]] = counts.get(it["kind"], 0) + 1
        print(f"inventory: {len(result['items'])} items @ {result['sha'][:10]} "
              + " ".join(f"{k}={v}" for k, v in sorted(counts.items())), file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
