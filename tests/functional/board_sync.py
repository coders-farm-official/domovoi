"""Compare a test board with the code's inventory and list what to change.

    python board_sync.py --inventory inventory.json --board board.json \\
                         --board-name web [--sha SHA] -o actions.json

``inventory.json`` comes from inventory.py. ``board.json`` is the board as
the session dumped it::

    {"cards": [{"id", "name", "desc", "list", "closed", "checklists"?}],
     "lists": [{"id", "name"}]}

A card covers the keys on its ``Covers:`` line (``**Covers:** a, b`` or
``a · b``). A card with no Covers line is a hand card: never obsoleted;
``suggest_covers`` may propose keys for it (low confidence). A hand card can
also claim keys through a checklist named ``Covers`` whose items end
`` ⟦<key>⟧`` (a checklist write, so no description edit is needed): those
keys count as covered, so no duplicate card is drafted for them. Archived
(closed) cards are ignored.

Actions (nothing is applied here; the session applies them):

* ``add``      one drafted card per inventory key on this board no card covers;
* ``obsolete`` one per card whose every Covers key left the code: the
               ``Pile: OBSOLETE ...`` line to prepend (never a delete);
* ``reword``   one per card whose covered item changed in a checkable way
               (its quoted title, search words or auth tier), or that covers
               a key that left the code beside ones that did not;
* ``suggest_covers``  keys a hand card seems to test;
* ``summary``  counts and the text of a "Sync <date> @ <sha>" card.

Grouped mode (``--group-by-area``; on by default for ``--board-name api``):
one card per inventory ``area``, named ``API-<AREA-SLUG> · <Area title>``,
with a ``Routes × callers`` checklist whose items end `` ⟦<key>⟧``. Board
cards may carry ``checklists: [{name, items: [{id, name, state}]}]``. A
card covers the keys on its Covers line and in its checklist items; a
Covers line of ``area:<slug>`` (with ``Covers-count: N``) means the
checklist alone holds them. Extra actions:

* ``add_items``      ``{card_id, checklist, items}``: new routes (or a tier's
                     new caller split) onto an existing area card;
* ``update_covers``  ``{card_id, old_line, new_line}``: the card's new
                     Covers (or Covers-count) line;
* ``obsolete_items`` ``{card_id, item_id, new_text}``: rename an item whose
                     route left the code (never a delete);
* ``reword_items``   ``{card_id, item_id, new_text}``: an item whose
                     route's auth tier changed.

``--fail-items-only`` (grouped mode): the full route × caller plan lives
in a private file, not on the board; a matrix run (api_matrix.py) adds a
checklist item only for a route that FAILED. So a card covers its whole
area (``Covers: area:<slug>`` + ``Covers-count: N``, the number of the
area's routes in the code), new area cards are drafted with no checklist,
and an existing card never gets ``add_items``, ``obsolete_items`` or
``reword_items`` for a route its checklist doesn't name (an item it does
name whose route left the code is still renamed OBSOLETE). ``update_covers``
fires when the area's route count changes (or the card's Covers line is
not yet the area form); a card whose area left the code is obsoleted.

Stdlib only. No network.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
from pathlib import Path

COVERS_RE = re.compile(r"^\*{0,2}Covers:\*{0,2}\s*(.+)$", re.M)
OBSOLETE_RE = re.compile(r"^\s*Pile:\s*OBSOLETE\b", re.I)
TITLE_RE = re.compile(r'Title:\s*"([^"]+)"')
WORDS_RE = re.compile(r"(?i)search words:\s*(.+)")
TIER_RE = re.compile(r"(?i)auth tier:\s*([a-z-]+)")
MAX_DESC = 2048

PREFIX = {"page": "PAGE", "setting": "SETG", "api": "API", "ws": "WS", "intent": "INT", "plugin": "PLG"}
APP_PREFIX = {"android": "AND", "ios": "IOS"}

PILE = {
    "page": "HARNESS (ft.py up --with-core; a browser on the throwaway dashboard)",
    "setting": "HARNESS (ft.py up --with-core; a browser on the throwaway dashboard)",
    "api": "HARNESS (ft.py up --with-core; HTTP calls to the throwaway web and core)",
    "ws": "HARNESS (ft.py up --with-core or vt.py up; a websocket client on the throwaway instance)",
    "intent": "HARNESS (vt.py up; vt.py say, then vt.py speak for the audio path)",
    "plugin": "HARNESS (ft.py up --with-core --plugin <zip>)",
    "android": "LOCAL (at.py on the emulator, against FT_LANE=mobile ft.py)",
    "ios": "LOCAL (the iPhone app in the Simulator, against a throwaway house)",
}

T = "TODO(session):"


def split_keys(text: str) -> list[str]:
    return [k.strip().strip("`").strip() for k in re.split(r"[,·]", text) if k.strip().strip("`").strip()]


def covers_of(desc: str) -> list[str]:
    keys: list[str] = []
    for m in COVERS_RE.finditer(desc or ""):
        for k in split_keys(m.group(1)):
            if k not in keys:
                keys.append(k)
    return keys


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2}


# ---------------------------------------------------------------------------
# Drafted cards


def _area(item: dict) -> str:
    d = item.get("details") or {}
    kind = item["kind"]
    if kind == "page":
        return (d.get("route") or "#").lstrip("#").split("/")[0] or "pages"
    if kind == "setting":
        return d.get("group") or "Settings"
    if kind in ("api", "ws"):
        segs = [s for s in (d.get("path") or "").split("/") if s and not s.startswith("{")]
        while segs and segs[0] in ("api", "v1", "ws"):
            segs = segs[1:]
        return segs[0] if segs else (d.get("path") or "/")
    if kind == "intent":
        return d.get("handler") or "intents"
    if kind == "plugin":
        return d.get("plugin") or d.get("slug") or "plugin"
    if kind == "app":
        return d.get("label") or d.get("route") or "app"
    return kind


_LIST_KIND = {"page": "Pages", "setting": "Settings", "api": "API", "ws": "Websockets",
              "intent": "Voice", "plugin": "Plugin", "app": "Screens"}


def pick_list(item: dict, lists: list[dict]) -> tuple[str, bool]:
    """The existing list whose name best matches the item's area, else a
    new list name. Returns (name, exists)."""
    area = _area(item)
    want = _words(area) | {area.lower()}
    best, score = None, 0
    for lst in lists:
        name = lst.get("name") or ""
        got = len(want & (_words(name) | {name.lower()}))
        if got > score:
            best, score = name, got
    if best:
        return best, True
    return f"{_LIST_KIND.get(item['kind'], item['kind'].title())} · {area}", False


def _auth_rows(tier: str, d: dict) -> tuple[list[str], list[str]]:
    gates = ", ".join(d.get("gates") or []) or "none"
    cookie = any(g in ("require_device_read", "require_device_media", "require_admin_read",
                         "require_admin_security_read")
                 for g in d.get("gates") or [])
    callers = ["signed out (no credential)", "a paired device (X-Device-Token)",
               "a household member (their own device, a chat they own)",
               "the admin (Bearer)", "a wrong or stale token"]
    if cookie:
        callers.append("the dashboard cookie alone")
    exp = {
        "public": ["2xx", "2xx", "2xx", "2xx", f"2xx ({T} confirm a bad token is ignored, not refused)", "2xx"],
        "read": ["401", "2xx", "2xx", "2xx", "401 (429 once the backoff bites)", "2xx"],
        "guest": ["2xx as a guest while guest access is on, else 401", "2xx", "2xx", "2xx", "401", "2xx"],
        "member": ["401", f"2xx for its own data, 403/404 for another person's ({T} confirm)", "2xx",
                   f"2xx ({T} confirm the admin rule)", "401", "401"],
        "admin": ["401", "401/403", "401/403", "2xx", "401",
                  "2xx (an admin read)" if cookie else "403 (cookies never authorise a write)"],
        "secret": ["401", "401", "401", "401", "401", "401"],
    }.get(tier, [f"{T} expected status"] * 6)
    steps = [f"As {c}: call it and record the status." for c in callers]
    expected = [f"{c}: {e}" for c, e in zip(callers, exp)]
    expected.append(f"Auth tier: {tier} (gates: {gates}).")
    return steps, expected


def _template(item: dict) -> dict:
    """Page / Method / Target / Preconditions / Steps / Expected / Assert."""
    kind, d = item["kind"], item.get("details") or {}
    if kind == "page":
        route = d.get("route", "")
        out = {
            "Page": route,
            "Method": "browser on the throwaway dashboard",
            "Target": f'{route} Title: "{item["title"]}"',
            "Preconditions": "ft.py up --with-core; ft.py seed all.",
            "Steps": [f"Open {route} signed out, then as a paired device, then as the admin.",
                      f"{T} exercise each control on the page (read the page's .jsx)."],
            "Expected": ["The page renders with no console error and no blank panel."],
            "Assert": ["No console error; every control does what its label says."],
        }
        if d.get("redirects_to"):
            out["Steps"] = [f"Open {route}."]
            out["Expected"] = [f"The address becomes {d['redirects_to']} (replaced, not pushed) and that page shows."]
            out["Assert"] = ["Back does not bounce to the old address."]
        return out
    if kind == "setting":
        route = d.get("route", "")
        out = {
            "Page": route,
            "Method": "browser on the throwaway dashboard",
            "Target": f'Settings → {d.get("group") or "?"} → Title: "{item["title"]}"',
            "Preconditions": "ft.py up --with-core; admin signed in for admin-only controls.",
            "Steps": [f"Open {route}.",
                      "Type each search word below in the Settings search box; the result opens this section.",
                      f"{T} change each control, reload, and check it stuck."],
            "Expected": ["The section opens at its own address and the search finds it.",
                         f"Search words: {d.get('words', '')}"],
            "Assert": ["A change survives a reload; a signed-out browser cannot change it."],
        }
        if d.get("sub"):
            out["Target"] += f" ({d['sub']})"
        return out
    if kind == "api":
        steps, expected = _auth_rows(d.get("auth", "public"), d)
        path = d.get("path", "")
        params = re.findall(r"\{(\w+)\}", path)
        return {
            "Page": f"{d.get('method', 'GET')} {path} ({d.get('service', '')})",
            "Method": "HTTP against the throwaway instance (ft.py status prints its addresses)",
            "Target": f"{d.get('method', 'GET')} {path}" + (f" — {d['doc']}" if d.get("doc") else ""),
            "Preconditions": "ft.py up --with-core (admin claimed, so the pre-setup grace is off); ft.py seed all."
                             + (f" {T} pick seeded values for {', '.join(params)}." if params else ""),
            "Steps": steps + ([f"{T} a valid body for the authorised call."]
                              if d.get("method") in ("POST", "PUT", "PATCH") else []),
            "Expected": expected,
            "Assert": ["No 5xx for any caller; a refused call changes nothing."],
        }
    if kind == "ws":
        frames = d.get("frames") or []
        return {
            "Page": f"WS {d.get('path', '')} ({d.get('service', '')})",
            "Method": "a websocket client against the throwaway instance",
            "Target": d.get("path", "") + (f" — {d['doc']}" if d.get("doc") else ""),
            "Preconditions": "ft.py up --with-core (or vt.py up for the core's satellite sockets).",
            "Steps": ["Connect signed out, with a wrong token, then with the right credential.",
                      ("Send/expect frame types: " + ", ".join(frames[:30])) if frames
                      else f"{T} the frame types (read the handler)."],
            "Expected": [f"Auth tier: {d.get('auth', 'handler')}. A refused caller is closed before any frame.",
                         f"{T} the close code for a refused caller."],
            "Assert": ["No frame reaches a refused caller."],
        }
    if kind == "intent":
        samples = d.get("samples") or []
        return {
            "Page": f"voice: {d.get('handler', '')}",
            "Method": "vt.py say (text), then vt.py speak (audio)",
            "Target": f"{d.get('handler', '')}.{d.get('action', '')}"
                      + (f" (fast paths: {', '.join(d.get('fast_paths') or [])})" if d.get("fast_paths") else "")
                      + (" (tool action)" if d.get("tool_action") else ""),
            "Preconditions": "vt.py up.",
            "Steps": ([f'vt.py say "{s}"' for s in samples[:4]] if samples else [])
            + [f"{T} phrases that reach the {d.get('action', '')} action (read the fast path)."],
            "Expected": [f"matched_handler = {d.get('handler', '')}; {T} the reply."],
            "Assert": ["turns.jsonl shows the handler and no fallback to Q&A."],
        }
    if kind == "plugin":
        part = d.get("part", "")
        base = {"Page": f"plugin {d.get('slug', '')}: {part}",
                "Method": "ft.py up --with-core --plugin <zip>",
                "Preconditions": f"The {d.get('plugin', '')} plugin installed and enabled."}
        if part == "page":
            base.update(Target=f'{d.get("route", "")} Title: "{item["title"]}"',
                        Steps=[f"Open {d.get('route', '')}.", f"{T} each control on the page."],
                        Expected=["The page renders with no console error."],
                        Assert=["Disabling the plugin removes the page and its nav item."])
        elif part == "handler":
            samples = d.get("samples") or []
            base.update(Method="vt.py up with the plugin, vt.py say",
                        Target=f"handler {d.get('handler', '')} (band {d.get('band')})",
                        Steps=[f'vt.py say "{s}"' for s in samples[:5]] or [f"{T} phrases."],
                        Expected=[f"matched_handler = {d.get('handler', '')}."],
                        Assert=["Disabled plugin: the phrase falls through to the core."])
        elif part == "setting":
            base.update(Target=f'setting {d.get("field", "")} Title: "{d.get("label", "")}" ({d.get("kind", "")}, {d.get("tier", "")})',
                        Steps=["Read the setting through the core's plugin settings API.",
                               "Change it as the admin; read it back.", f"{T} its effect."],
                        Expected=[d.get("help", "") or f"{T} what it changes.",
                                  "A non-admin cannot change it."],
                        Assert=["The value persists across a core restart."])
        else:
            base.update(Target=f'home card {d.get("id", "")} Title: "{item["title"]}"',
                        Steps=["Open #home.", f"{T} the card's content and its on/off switch."],
                        Expected=["The card shows (default on: " + str(d.get("default_on")) + ")."],
                        Assert=["No console error."])
        return base
    if kind == "app":
        return {
            "Page": f"{d.get('platform', '')}: {d.get('route', '')}",
            "Method": "at.py" if d.get("platform") == "android" else "the Simulator",
            "Target": f'screen {d.get("route", "")} Title: "{item["title"]}"',
            "Preconditions": "The app paired with a throwaway house (seeded).",
            "Steps": [f"Open the {d.get('route', '')} screen from the launcher.", f"{T} each control."],
            "Expected": ["The screen renders with the house's data."],
            "Assert": ["No crash in logcat / the device log."],
        }
    return {"Page": "", "Method": "", "Target": item["title"], "Preconditions": "",
            "Steps": [f"{T} steps."], "Expected": [f"{T} expected."], "Assert": []}


def _render(item: dict, sha: str, date: str, t: dict) -> str:
    pile = PILE.get(item["board"] if item["kind"] == "app" else item["kind"], "HARNESS")

    def block(name: str, val) -> str:
        if isinstance(val, list):
            return f"**{name}:**\n" + "\n".join(f"{i}. {v}" for i, v in enumerate(val, 1))
        return f"**{name}:** {val}"

    head = [f"Pile: {pile}"]
    tail = [block("Refs", item["source"]), block("Covers", item["key"]), "---", f"Generated {date} @ {sha}"]
    middle = [block(n, t.get(n, "")) for n in ("Page", "Method", "Target", "Preconditions", "Steps",
                                                   "Expected", "Assert")]
    desc = "\n".join(head + middle + tail)
    # Too long: shorten the longest middle block until it fits (Covers and
    # the footer are never cut).
    while len(desc) > MAX_DESC:
        i = max(range(len(middle)), key=lambda j: len(middle[j]))
        over = len(desc) - MAX_DESC
        keep = max(20, len(middle[i]) - over - 2)
        middle[i] = middle[i][:keep].rstrip() + "…"
        desc = "\n".join(head + middle + tail)
    return desc


def prefix_of(item: dict) -> str:
    if item["kind"] == "app":
        return APP_PREFIX.get(item["board"], "APP")
    return PREFIX.get(item["kind"], "CARD")


# ---------------------------------------------------------------------------


def suggest(card: dict, items: list[dict]) -> tuple[list[str], str]:
    """Keys a hand card's text points at: an exact route/path/handler in
    its text first, then strong title-word overlap."""
    text = f"{card.get('name', '')}\n{card.get('desc', '')}"
    low = text.lower()
    hits: list[tuple[int, str]] = []
    for it in items:
        d = it.get("details") or {}
        score = 0
        for needle in (d.get("route"), d.get("path") and f"{d.get('method', '')} {d.get('path')}".strip(),
                       d.get("path")):
            if needle and len(needle) > 3 and re.search(re.escape(needle.lower()) + r"(?![\w/-])", low):
                score = max(score, 3)
        if it["kind"] == "intent" and d.get("handler") and re.search(rf"\b{re.escape(d['handler'])}\b", low):
            score = max(score, 1)
        tw = _words(it["title"])
        if len(tw) >= 2 and tw <= _words(text):
            score = max(score, 2)
        if score:
            hits.append((score, it["key"]))
    hits.sort(key=lambda h: (-h[0], h[1]))
    top = [k for s, k in hits if s == hits[0][0]][:5] if hits else []
    why = {3: "its text names the route or path", 2: "every word of the item's title is in its text",
           1: "its text names the handler"}.get(hits[0][0] if hits else 0, "")
    return top, why


def sync(inventory: dict, board: dict, board_name: str, sha: str | None = None,
         today: str | None = None) -> dict:
    sha = sha or inventory.get("sha") or "unknown"
    short = sha[:10]
    date = today or _dt.date.today().isoformat()
    all_items = {it["key"]: it for it in inventory.get("items", [])}
    here = [it for it in inventory.get("items", []) if it["board"] == board_name]
    lists = [lst for lst in board.get("lists", []) if not lst.get("closed")]
    cards = board.get("cards", [])
    open_cards = [c for c in cards if not c.get("closed")]

    covered: set[str] = set()
    obsolete, reword, hand = [], [], []
    for c in open_cards:
        desc = c.get("desc") or ""
        keys = covers_of(desc)
        marked = bool(OBSOLETE_RE.match(desc))
        if not keys:
            if not marked and not (c.get("name") or "").startswith("Sync "):
                hand.append(c)
            continue
        live = [k for k in keys if k in all_items]
        gone = [k for k in keys if k not in all_items]
        if marked:
            if live and not gone:
                reword.append({"card_id": c.get("id"), "card_name": c.get("name"), "keys": live,
                               "reason": "marked OBSOLETE, but every key it covers is in the code again"})
            continue
        covered.update(live)
        if not live:
            obsolete.append({"card_id": c.get("id"), "card_name": c.get("name"), "keys": gone,
                             "prepend": f"Pile: OBSOLETE - {', '.join(gone)} no longer in the code @ {short}"})
            continue
        reasons = []
        if gone:
            reasons.append(f"covers {', '.join(gone)}, no longer in the code")
        its = [all_items[k] for k in live]
        tm = TITLE_RE.search(desc)
        if tm:
            titles = {it["title"] for it in its} | {(it.get("details") or {}).get("label", "") for it in its}
            if tm.group(1) not in titles:
                now = " / ".join(sorted(t for t in {it["title"] for it in its} if t))
                reasons.append(f'quotes the title "{tm.group(1)}", the code now says "{now}"')
        wm = WORDS_RE.search(desc)
        if wm:
            quoted = set(wm.group(1).split())
            for it in its:
                words = (it.get("details") or {}).get("words")
                if words is not None and it["kind"] == "setting" and set(words.split()) != quoted:
                    added = sorted(set(words.split()) - quoted)
                    dropped = sorted(quoted - set(words.split()))
                    reasons.append(f"search words of {it['key']} changed (+{' '.join(added) or '-'}"
                                   f" / -{' '.join(dropped) or '-'})")
        am = TIER_RE.search(desc)
        if am:
            for it in its:
                tier = (it.get("details") or {}).get("auth")
                if it["kind"] in ("api", "ws") and tier and tier != am.group(1).lower():
                    reasons.append(f"Expected says auth tier {am.group(1)}, {it['key']} is now {tier}")
        if reasons:
            reword.append({"card_id": c.get("id"), "card_name": c.get("name"), "keys": live,
                           "reason": "; ".join(reasons)})

    # Hand cards that claim keys through a "Covers" checklist (never
    # obsoleted from it: the card stays a hand card).
    for c in open_cards:
        covered.update(k for k in checklist_covers(c) if k in all_items)

    # Next number per prefix, over every card (archived ones too, so a
    # number is never reused).
    next_no: dict[str, int] = {}
    for c in cards:
        m = re.match(r"\s*([A-Z]+)-(\d+)\b", c.get("name") or "")
        if m:
            next_no[m.group(1)] = max(next_no.get(m.group(1), 0), int(m.group(2)))
    add = []
    for it in sorted(here, key=lambda x: x["key"]):
        if it["key"] in covered:
            continue
        p = prefix_of(it)
        next_no[p] = next_no.get(p, 0) + 1
        list_name, exists = pick_list(it, lists)
        add.append({"key": it["key"], "card": {
            "name": f"{p}-{next_no[p]:02d} · {it['title']}",
            "list": list_name, "list_exists": exists,
            "desc": _render(it, short, date, _template(it))}})

    suggestions = []
    for c in hand:
        keys, why = suggest(c, here)
        if keys:
            suggestions.append({"card_id": c.get("id"), "card_name": c.get("name"), "keys": keys,
                                "confidence": "low", "why": why})

    counts = {"inventory_on_board": len(here), "cards_open": len(open_cards), "hand_cards": len(hand),
              "covered": len(covered & {it["key"] for it in here}), "add": len(add),
              "obsolete": len(obsolete), "reword": len(reword), "suggest_covers": len(suggestions)}
    new_lists = sorted({a["card"]["list"] for a in add if not a["card"]["list_exists"]})
    lines = [f"Board: {board_name}", f"Inventory @ {short}, generated {inventory.get('generated', '?')}", ""]
    lines += [f"- {k.replace('_', ' ')}: {v}" for k, v in counts.items()]
    if new_lists:
        lines += ["", "New lists: " + ", ".join(new_lists)]
    if obsolete:
        lines += ["", "Obsolete: " + ", ".join(str(o["card_name"]) for o in obsolete[:20])
                  + (" …" if len(obsolete) > 20 else "")]
    summary_desc = "\n".join(lines)
    if len(summary_desc) > MAX_DESC:
        summary_desc = summary_desc[:MAX_DESC - 1] + "…"
    return {
        "board": board_name, "sha": sha, "date": date,
        "add": add, "obsolete": obsolete, "reword": reword, "suggest_covers": suggestions,
        "summary": {"counts": counts, "new_lists": new_lists,
                    "card": {"name": f"Sync {date} @ {short}", "desc": summary_desc}},
    }


# ---------------------------------------------------------------------------
# Grouped mode (the API board): one card per area, a checklist of route ×
# caller items.

CHECKLIST = "Routes × callers"
MAX_ITEM = 400
# ``area:<slug>`` (what this tool drafts) or ``area:<area name>``
# (``area:core:admin/config``): both name the same area.
AREA_COVERS_RE = re.compile(r"^area:([A-Za-z0-9:/{}_.-]+)$")
COVERS_COUNT_RE = re.compile(r"^\*{0,2}Covers-count:\*{0,2}\s*(\d+)\s*$", re.M)
AREA_NAME_RE = re.compile(r"^\s*API-([A-Z0-9]+(?:-[A-Z0-9]+)*) · ")
ITEM_KEY_RE = re.compile(r" ⟦([^⟧]+)⟧\s*$")
ITEM_OBSOLETE_RE = re.compile(r"^\s*OBSOLETE\b")

CALLERS = ("signed out", "paired device", "member", "admin", "wrong token")
_TIER_EXPECT = {
    "public": ("2xx", "2xx", "2xx", "2xx", "2xx (a bad token is ignored, not refused)"),
    "read": ("401", "2xx", "2xx", "2xx", "401 (429 once the backoff bites)"),
    "guest": ("2xx while guest access is on, else 401", "2xx", "2xx", "2xx", "401"),
    "member": ("401", "2xx for its own data, 403/404 for another person's", "2xx", "2xx", "401"),
    "admin": ("401", "401/403", "401/403", "2xx", "401"),
    "secret": ("401", "401", "401", "401", "401"),
}


def area_slug(area: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", area.lower()).strip("-") or "area"


def checklist_covers(card: dict) -> list[str]:
    """Keys a card claims in a checklist named ``Covers`` (items ending
    `` ⟦<key>⟧``)."""
    keys: list[str] = []
    for cl in card.get("checklists") or []:
        if (cl.get("name") or "").strip().lower() != "covers":
            continue
        for it in cl.get("items") or []:
            k = item_key(it.get("name") or "")
            if k and k not in keys:
                keys.append(k)
    return keys


def item_key(text: str) -> str | None:
    """The route key at the end of a checklist item (`` ⟦api:GET /x⟧``)."""
    m = ITEM_KEY_RE.search(text or "")
    return m.group(1) if m else None


def route_items(item: dict) -> list[str]:
    """The checklist items for one route: one per caller, callers with the
    same expectation under the route's tier folded into one item."""
    d = item.get("details") or {}
    label = f"{'WS' if item['kind'] == 'ws' else d.get('method', 'GET')} {d.get('path', '')}"
    exp = _TIER_EXPECT.get(d.get("auth", ""))
    groups: list[tuple[list[str], str]] = []
    if exp is None:                       # handler / unknown: the session reads the code
        groups.append((list(CALLERS), T))
    else:
        for caller, e in zip(CALLERS, exp):
            for g in groups:
                if g[1] == e:
                    g[0].append(caller)
                    break
            else:
                groups.append(([caller], e))
    out = []
    tail = f" ⟦{item['key']}⟧"
    for callers, e in groups:
        text = f"{label} · {', '.join(callers)} → expect {e}"
        if len(text) + len(tail) > MAX_ITEM:
            text = text[:MAX_ITEM - len(tail) - 1] + "…"
        out.append(text + tail)
    return out


def _area_desc(area: str, title: str, its: list[dict], sha: str, date: str,
               covers: list[str] | None = None, area_form: bool = False) -> str:
    """The desc of an area card: the full Covers line when it fits in
    MAX_DESC, else ``area:<slug>`` and ``Covers-count`` (the checklist then
    holds the keys)."""
    services = sorted({(it.get("details") or {}).get("service", "") for it in its} - {""})
    tiers = sorted({(it.get("details") or {}).get("auth", "?") for it in its})
    files = sorted({it["source"].split(":", 1)[0] for it in its})
    head = [
        f"Pile: {PILE['api']}",
        f"**Area:** {title} ({', '.join(services) or '?'}; {len(its)} routes; tiers {', '.join(tiers)})",
        "**Method:** HTTP / websocket calls against the throwaway instance (ft.py status prints its addresses)",
        "**Preconditions:** ft.py up --with-core (admin claimed, so the pre-setup grace is off); ft.py seed all.",
        f"**Steps:**\n1. For each `{CHECKLIST}` item: call the route as that caller and record the status.\n"
        f"2. {T} a valid body for each authorised write; seeded values for path parameters.\n"
        "3. Tick the item once run; post results to the card's Run history.",
        "**Expected:** each item's `expect`.",
        "**Assert:** No 5xx for any caller; a refused call changes nothing.",
        "**Refs:** " + ", ".join(files),
    ]
    keys = covers if covers is not None else [it["key"] for it in its]
    foot = ["---", f"Generated {date} @ {sha}"]
    desc = "\n".join(head + ["**Covers:** " + ", ".join(keys)] + foot)
    if area_form or len(desc) > MAX_DESC:
        desc = "\n".join(head + [f"**Covers:** area:{area_slug(area)}", f"**Covers-count:** {len(keys)}"] + foot)
    if len(desc) > MAX_DESC:              # a huge Refs line: cut it, never the Covers lines
        over = len(desc) - MAX_DESC
        head[-1] = head[-1][:max(20, len(head[-1]) - over - 2)] + "…"
        desc = "\n".join(head + [f"**Covers:** area:{area_slug(area)}", f"**Covers-count:** {len(keys)}"] + foot)
    return desc


def _card_checklist_items(card: dict) -> list[dict]:
    out = []
    for cl in card.get("checklists") or []:
        if (cl.get("name") or "") == CHECKLIST:
            out += cl.get("items") or []
    return out


def _covers_line(desc: str) -> str | None:
    m = COVERS_RE.search(desc or "")
    return m.group(0) if m else None


def _card_area(card: dict, slugs: set[str]) -> str | None:
    """The area slug an area card is for: its ``area:`` Covers form, else
    its ``API-<SLUG> ·`` name."""
    for k in covers_of(card.get("desc") or ""):
        m = AREA_COVERS_RE.match(k)
        if m:
            return area_slug(m.group(1))
    m = AREA_NAME_RE.match(card.get("name") or "")
    if m and m.group(1).lower() in slugs:
        return m.group(1).lower()
    return None


def sync_grouped(inventory: dict, board: dict, board_name: str, sha: str | None = None,
                 today: str | None = None, fail_items_only: bool = False) -> dict:
    sha = sha or inventory.get("sha") or "unknown"
    short = sha[:10]
    date = today or _dt.date.today().isoformat()
    all_items = {it["key"]: it for it in inventory.get("items", [])}
    here = [it for it in inventory.get("items", []) if it["board"] == board_name]
    lists = [lst for lst in board.get("lists", []) if not lst.get("closed")]
    cards = board.get("cards", [])
    open_cards = [c for c in cards if not c.get("closed")]

    areas: dict[str, dict] = {}           # slug -> {area, title, items}
    for it in here:
        d = it.get("details") or {}
        area = it.get("area") or d.get("area") or f"{_area(it)}"
        a = areas.setdefault(area_slug(area), {"area": area, "title": d.get("area_title") or area, "items": []})
        a["items"].append(it)
    slugs = set(areas)

    covered: set[str] = set()
    area_cards: dict[str, dict] = {}      # slug -> card
    keyed_cards: list[dict] = []          # per-key cards (a Covers line of route keys)
    hand: list[dict] = []
    obsolete, reword = [], []
    add_items, obsolete_items, reword_items, update_covers = [], [], [], []
    for c in open_cards:
        desc = c.get("desc") or ""
        slug = _card_area(c, slugs)
        cl_items = _card_checklist_items(c)
        cl_keys = [k for k in (item_key(i.get("name") or "") for i in cl_items) if k]
        if slug is None and not cl_keys:
            keys = covers_of(desc)
            if keys:
                keyed_cards.append(c)
            elif not OBSOLETE_RE.match(desc) and not (c.get("name") or "").startswith("Sync "):
                hand.append(c)
            continue
        if slug is None:                  # keys in a checklist, but an area we no longer have
            slug = "?" + (c.get("id") or "")
        if slug in area_cards:            # two cards for one area: the second is read per item only
            slug = "?" + (c.get("id") or "")
        area_cards[slug] = c

    # Area cards: what each covers, then the item-level diff.
    for slug, c in area_cards.items():
        if fail_items_only:
            _fail_only_card(slug, c, areas, all_items, short, covered, obsolete, reword, obsolete_items,
                            update_covers)
            continue
        desc = c.get("desc") or ""
        marked = bool(OBSOLETE_RE.match(desc))
        cl_items = _card_checklist_items(c)
        desc_keys = [k for k in covers_of(desc) if not AREA_COVERS_RE.match(k)]
        live_items = [i for i in cl_items if not ITEM_OBSOLETE_RE.match(i.get("name") or "")]
        keys: list[str] = []
        for k in desc_keys + [item_key(i.get("name") or "") for i in live_items]:
            if k and k not in keys:
                keys.append(k)
        live = [k for k in keys if k in all_items]
        gone = [k for k in keys if k not in all_items]
        if marked:
            if live and not gone:
                reword.append({"card_id": c.get("id"), "card_name": c.get("name"), "keys": live,
                               "reason": "marked OBSOLETE, but every key it covers is in the code again"})
            continue
        covered.update(live)
        for i in live_items:
            k = item_key(i.get("name") or "")
            if k in gone:
                obsolete_items.append({"card_id": c.get("id"), "item_id": i.get("id"), "key": k,
                                       "new_text": f"OBSOLETE @ {short} · {i.get('name')}"})
        if keys and not live:
            shown = ", ".join(gone[:8]) + (f" … (+{len(gone) - 8} more)" if len(gone) > 8 else "")
            obsolete.append({"card_id": c.get("id"), "card_name": c.get("name"), "keys": gone,
                             "prepend": f"Pile: OBSOLETE - {shown} no longer in the code @ {short}"})
            continue
        # A live route whose items no longer match its tier: reword in
        # place (same item id), add or retire the difference.
        for k in live:
            want = route_items(all_items[k])
            have = [i for i in live_items if item_key(i.get("name") or "") == k]
            if not have:
                continue                  # covered by the Covers line only: add_items below
            stale = [i for i in have if i.get("name") not in want]
            missing = [t for t in want if t not in {i.get("name") for i in have}]
            for i, t in zip(stale, missing):
                reword_items.append({"card_id": c.get("id"), "item_id": i.get("id"), "key": k,
                                     "old_text": i.get("name"), "new_text": t})
            if len(missing) > len(stale):
                add_items.append({"card_id": c.get("id"), "card_name": c.get("name"), "checklist": CHECKLIST,
                                  "keys": [k], "items": missing[len(stale):]})
            for i in stale[len(missing):]:
                obsolete_items.append({"card_id": c.get("id"), "item_id": i.get("id"), "key": k,
                                       "new_text": f"OBSOLETE @ {short} · {i.get('name')}"})
        # Covered by the desc but with no checklist item yet.
        no_items = [k for k in live if not any(item_key(i.get("name") or "") == k for i in live_items)]
        if no_items:
            add_items.append({"card_id": c.get("id"), "card_name": c.get("name"), "checklist": CHECKLIST,
                              "keys": no_items, "items": [t for k in no_items for t in route_items(all_items[k])]})

    # Per-key cards on a grouped board: their keys count as covered and they
    # are obsoleted / reworded the per-key way.
    if keyed_cards:
        legacy = sync(inventory, {"cards": keyed_cards, "lists": lists}, "\0none", sha, date)
        obsolete += legacy["obsolete"]
        reword += legacy["reword"]
        for c in keyed_cards:
            covered.update(k for k in covers_of(c.get("desc") or "") if k in all_items)

    # New routes: onto the area's card, or a new area card.
    add = []
    for slug, a in sorted(areas.items()):
        new = [it for it in sorted(a["items"], key=lambda x: x["key"]) if it["key"] not in covered]
        if not new:
            continue
        c = area_cards.get(slug)
        if c is None:
            list_name, exists = _pick_area_list(a, lists)
            card = {"name": f"API-{slug.upper()} · {a['title']}",
                    "list": list_name, "list_exists": exists,
                    "desc": _area_desc(a["area"], a["title"], new, short, date, area_form=fail_items_only)}
            if not fail_items_only:
                card["checklists"] = [{"name": CHECKLIST, "items": [t for it in new for t in route_items(it)]}]
            add.append({"area": a["area"], "keys": [it["key"] for it in new], "card": card})
            continue
        if fail_items_only:              # covered by the card's area: _fail_only_card
            continue
        add_items.append({"card_id": c.get("id"), "card_name": c.get("name"), "checklist": CHECKLIST,
                          "keys": [it["key"] for it in new], "items": [t for it in new for t in route_items(it)]})
        desc = c.get("desc") or ""
        old_line = _covers_line(desc)
        old_keys = covers_of(desc)
        if old_keys and any(AREA_COVERS_RE.match(k) for k in old_keys):
            n = len({k for k in (item_key(i.get("name") or "") for i in _card_checklist_items(c)) if k}
                    | {it["key"] for it in new})
            cm = COVERS_COUNT_RE.search(desc)
            update_covers.append({"card_id": c.get("id"), "card_name": c.get("name"),
                                  "old_line": cm.group(0) if cm else None,
                                  "new_line": f"**Covers-count:** {n}"})
        elif old_line:
            keys = old_keys + [it["key"] for it in new if it["key"] not in old_keys]
            new_line = "**Covers:** " + ", ".join(keys)
            if len(desc) - len(old_line) + len(new_line) > MAX_DESC:
                new_line = f"**Covers:** area:{slug}\n**Covers-count:** {len(keys)}"
            update_covers.append({"card_id": c.get("id"), "card_name": c.get("name"),
                                  "old_line": old_line, "new_line": new_line})

    suggestions = []
    for c in hand:
        keys, why = suggest(c, here)
        if keys:
            suggestions.append({"card_id": c.get("id"), "card_name": c.get("name"), "keys": keys,
                                "confidence": "low", "why": why})

    counts = {"inventory_on_board": len(here), "areas": len(areas), "cards_open": len(open_cards),
              "area_cards": len(area_cards), "hand_cards": len(hand),
              "covered": len(covered & {it["key"] for it in here}), "add": len(add),
              "add_items": sum(len(a["items"]) for a in add_items)
              + sum(len(cl["items"]) for a in add for cl in a["card"].get("checklists") or []),
              "update_covers": len(update_covers), "obsolete": len(obsolete),
              "obsolete_items": len(obsolete_items), "reword": len(reword),
              "reword_items": len(reword_items), "suggest_covers": len(suggestions)}
    new_lists = sorted({a["card"]["list"] for a in add if not a["card"]["list_exists"]})
    lines = [f"Board: {board_name} (grouped by area{'; failure items only' if fail_items_only else ''})",
             f"Inventory @ {short}, generated {inventory.get('generated', '?')}", ""]
    lines += [f"- {k.replace('_', ' ')}: {v}" for k, v in counts.items()]
    if new_lists:
        lines += ["", "New lists: " + ", ".join(new_lists)]
    if obsolete:
        lines += ["", "Obsolete: " + ", ".join(str(o["card_name"]) for o in obsolete[:20])
                  + (" …" if len(obsolete) > 20 else "")]
    summary_desc = "\n".join(lines)
    if len(summary_desc) > MAX_DESC:
        summary_desc = summary_desc[:MAX_DESC - 1] + "…"
    return {
        "board": board_name, "sha": sha, "date": date, "grouped": True,
        "fail_items_only": fail_items_only,
        "add": add, "add_items": add_items, "update_covers": update_covers,
        "obsolete": obsolete, "obsolete_items": obsolete_items,
        "reword": reword, "reword_items": reword_items, "suggest_covers": suggestions,
        "summary": {"counts": counts, "new_lists": new_lists,
                    "card": {"name": f"Sync {date} @ {short}", "desc": summary_desc}},
    }


def _fail_only_card(slug: str, c: dict, areas: dict, all_items: dict, short: str, covered: set,
                    obsolete: list, reword: list, obsolete_items: list, update_covers: list) -> None:
    """One area card under ``--fail-items-only``: it covers its whole area;
    its checklist holds only failure items (a matrix run's), so a route
    missing from it is not news. An item naming a route that left the code
    is renamed OBSOLETE; the Covers-count follows the area's route count."""
    desc = c.get("desc") or ""
    cl_items = _card_checklist_items(c)
    live_items = [i for i in cl_items if not ITEM_OBSOLETE_RE.match(i.get("name") or "")]
    a = areas.get(slug)
    area_keys = [it["key"] for it in a["items"]] if a else []
    extra = [k for k in covers_of(desc) if not AREA_COVERS_RE.match(k)]
    item_keys = [k for k in (item_key(i.get("name") or "") for i in live_items) if k]
    if OBSOLETE_RE.match(desc):
        if a:
            reword.append({"card_id": c.get("id"), "card_name": c.get("name"), "keys": area_keys,
                           "reason": "marked OBSOLETE, but its area is in the code again"})
        return
    covered.update(area_keys)
    covered.update(k for k in extra + item_keys if k in all_items)
    for i in live_items:
        k = item_key(i.get("name") or "")
        if k and k not in all_items:
            obsolete_items.append({"card_id": c.get("id"), "item_id": i.get("id"), "key": k,
                                   "new_text": f"OBSOLETE @ {short} · {i.get('name')}"})
    if not a:
        gone = [k for k in extra + item_keys if k not in all_items]
        obsolete.append({"card_id": c.get("id"), "card_name": c.get("name"), "keys": gone,
                         "prepend": f"Pile: OBSOLETE - area {slug} no longer in the code @ {short}"})
        return
    n = len(area_keys)
    cm = COVERS_COUNT_RE.search(desc)
    area_form = any(AREA_COVERS_RE.match(k) for k in covers_of(desc))
    if area_form and cm and int(cm.group(1)) == n:
        return
    if area_form:
        update_covers.append({"card_id": c.get("id"), "card_name": c.get("name"),
                              "old_line": cm.group(0) if cm else None,
                              "new_line": f"**Covers-count:** {n}"})
    else:
        update_covers.append({"card_id": c.get("id"), "card_name": c.get("name"),
                              "old_line": _covers_line(desc),
                              "new_line": f"**Covers:** area:{slug}\n**Covers-count:** {n}"})


def _pick_area_list(area: dict, lists: list[dict]) -> tuple[str, bool]:
    core = area["area"].startswith("core:")
    want = _words(area["title"].replace("Core · ", "")) - {"other", "routes"}
    best, score = None, 0
    for lst in lists:
        name = lst.get("name") or ""
        got = len(want & _words(name))
        if got > score:
            best, score = name, got
    if best:
        return best, True
    want_name = "API · Core" if core else "API · Web dashboard"
    return want_name, any((lst.get("name") or "") == want_name for lst in lists)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--inventory", type=Path, required=True)
    ap.add_argument("--board", type=Path, required=True)
    ap.add_argument("--board-name", required=True, help="web, api, voice, plugin, android or ios")
    ap.add_argument("--sha", help="the commit the cards are stamped with (default: the inventory's)")
    ap.add_argument("--group-by-area", action=argparse.BooleanOptionalAction, default=None,
                    help="one card per area with a route × caller checklist (default: on for the api board)")
    ap.add_argument("--fail-items-only", action="store_true",
                    help="grouped mode: cards cover their whole area (Covers: area:<slug> + Covers-count); "
                         "no route × caller checklist is drafted or diffed (a matrix run adds failure items)")
    ap.add_argument("-o", "--output", type=Path, help="write JSON here (default: stdout)")
    args = ap.parse_args(argv)
    inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
    board = json.loads(args.board.read_text(encoding="utf-8"))
    grouped = args.board_name == "api" if args.group_by_area is None else args.group_by_area
    if args.fail_items_only and not grouped:
        ap.error("--fail-items-only needs grouped mode (--board-name api or --group-by-area)")
    if grouped:
        result = sync_grouped(inventory, board, args.board_name, args.sha,
                              fail_items_only=args.fail_items_only)
    else:
        result = sync(inventory, board, args.board_name, args.sha)
    text = json.dumps(result, indent=1, ensure_ascii=False) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8", newline="\n")
        c = result["summary"]["counts"]
        extra = (f", add_items {c['add_items']}, update_covers {c['update_covers']}, "
                 f"obsolete_items {c['obsolete_items']}, reword_items {c['reword_items']}") if grouped else ""
        print(f"board_sync: {args.board_name}: add {c['add']}, obsolete {c['obsolete']}, "
              f"reword {c['reword']}, suggest {c['suggest_covers']}{extra}", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
