"""The user manual's content file: in sync with its source, every link
real, every "try saying" phrase routed where the manual says.

``web/static/manual-content.json`` is what the dashboard (#manual) and the
Android app render; ``scripts/manual/build_manual.py`` makes it from
``scripts/manual/manual.md``. A manual that names a Settings tab that
moved, links a doc heading that was renamed, or offers a phrase another
handler now takes is wrong in front of a household, and nothing else
would notice. So:

* the file is exactly what the generator makes from the source;
* it parses, every piece has a page, nothing links a missing piece;
* every route exists: dashboard pages (index.html's core routes),
  Settings tabs (settings.jsx SETTINGS_TABS), Music tabs, and the app's
  screens and Settings tabs (Routes.kt, SettingsScreen.kt);
* every "More detail" doc exists, and so does its heading;
* every fast-path phrase reaches its handler through the router's own
  decision (``plan_route``: no model, no database). LLM-routed phrases
  are marked in the file and only checked for not being taken by another
  handler's fast path; a Q&A phrase must reach no fast path at all;
  pending phrases (behaviour another branch is building) must not reach
  their handler yet, and fail here once they do, so their mark comes off.
* every unreleased release-notes entry names the manual page that covers
  it, or says why none does (docs/CONTRIBUTING.md, "Release notes and the
  manual").

Pure file reads and the router's pure planner: no DB, never skips.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

from domovoi.handlers import HANDLER_BY_NAME
from domovoi.router import plan_route


@pytest.fixture(autouse=True)
def _documents_folder_of_our_own(tmp_path, monkeypatch):
    """The read fast path looks at Documents' names (handlers/documents.py):
    an empty folder of the test's own, never the machine's ~/Documents."""
    from domovoi.config import settings
    from domovoi.voice_docs import reading

    d = tmp_path / "Documents"
    d.mkdir()
    monkeypatch.setattr(settings, "documents_dir", str(d))
    reading.invalidate()
    yield d
    reading.invalidate()

REPO = Path(__file__).resolve().parents[2]
CONTENT = REPO / "web" / "static" / "manual-content.json"
STATIC = REPO / "web" / "static"
ANDROID = REPO / "android" / "app" / "src" / "main" / "java" / "com" / "domovoi" / "app"


def _generator():
    spec = importlib.util.spec_from_file_location("build_manual", REPO / "scripts" / "manual" / "build_manual.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GEN = _generator()
DOC = json.loads(CONTENT.read_text(encoding="utf-8"))


def _pages() -> list[dict]:
    return [DOC["start"], *DOC["pieces"]]


def _phrases() -> list[dict]:
    return [p for pg in _pages() for b in pg["blocks"] if b["type"] == "say" for p in b["phrases"]]


def _all_text() -> str:
    return json.dumps(DOC, ensure_ascii=False)


# ── the file and its source ───────────────────────────────────────────────


def test_the_content_file_is_what_the_source_makes() -> None:
    made = GEN.render(GEN.build())
    assert CONTENT.read_bytes() == made, (
        "web/static/manual-content.json is out of date: run python scripts/manual/build_manual.py"
    )


def test_the_generator_refuses_a_phrase_with_no_routing_claim(tmp_path) -> None:
    src = (REPO / "scripts" / "manual" / "manual.md").read_text(encoding="utf-8")
    bad = tmp_path / "manual.md"
    bad.write_text(src.replace('- "never mind"', '- "never mind"\n- "open the pod bay doors"'), encoding="utf-8")
    with pytest.raises(GEN.SourceError, match="open the pod bay doors"):
        GEN.build(bad)


def test_the_generator_refuses_an_unlinked_settings_path(tmp_path) -> None:
    src = (REPO / "scripts" / "manual" / "manual.md").read_text(encoding="utf-8")
    bad = tmp_path / "manual.md"
    bad.write_text(src.replace("Wait for the greeting", "See Settings → Voices. Wait for the greeting"),
                   encoding="utf-8")
    with pytest.raises(GEN.SourceError, match="outside a link"):
        GEN.build(bad)


# ── shape ─────────────────────────────────────────────────────────────────


def test_it_parses_and_every_piece_has_a_page() -> None:
    assert DOC["schema"] == "domovoi-manual/2"
    pieces = {p["id"]: p for p in DOC["pieces"]}
    assert len(pieces) == len(DOC["pieces"]), "duplicate piece ids"
    topics = {t["id"]: t for t in DOC["topics"]}
    assert DOC["centre"]["opens"] in topics and topics[DOC["centre"]["opens"]].get("centre")
    for t in DOC["topics"]:
        assert 1 <= len(t["pieces"]) <= 7, t["id"]
        for pid in t["pieces"]:
            assert pid in pieces, f"{t['id']} lists a missing piece {pid}"
            assert pieces[pid]["topic"] == t["id"]
    for p in DOC["pieces"]:
        assert p["title"] and p["subtitle"] and p["keywords"], p["id"]
        assert p["blocks"], f"{p['id']} has no page"
        if "alias_of" in p:
            assert p["alias_of"] in pieces
    assert {p["id"] for p in DOC["pieces"]} == {pid for t in DOC["topics"] for pid in t["pieces"]}


def test_nothing_links_a_missing_piece() -> None:
    ids = {p["id"] for p in DOC["pieces"]}
    linked = set(re.findall(r"\]\(node:([a-z0-9-]+)\)", _all_text()))
    assert linked and linked <= ids, sorted(linked - ids)


def test_the_checklist_ticks_from_known_signals() -> None:
    known = {"admin_claimed", "internet_answered", "rooms", "room_heard", "people", "music", "phone_app"}
    cl = DOC["start"]["checklist"]
    assert len(cl) == 7
    for item in cl:
        assert item["done_when"] in known
        assert set(item["platforms"]) <= {"dashboard", "app"}
    assert any(b["type"] == "checklist" for b in DOC["start"]["blocks"])


def test_the_live_slots_are_known() -> None:
    slots = {b["slot"] for pg in _pages() for b in pg["blocks"] if b["type"] == "live"}
    assert slots == {"things-to-say", "rooms", "plugins", "wake-word"}


def test_the_wake_word_is_the_new_install_word_out_of_the_box() -> None:
    """A new install's rooms are given the published "Domovoi" word (owner,
    2026-11-14, domovoi/wake_default.py); an upgraded house keeps "Hey
    Jarvis", which the manual shows once its rooms report it (umWake leads
    with the word most rooms use). Both names must be known."""
    from domovoi import wake_default

    ww = DOC["wake_word"]
    assert ww["default"] == wake_default.NEW_INSTALL_WORD
    assert ww["names"][wake_default.NEW_INSTALL_WORD] == wake_default.PUBLISHED[
        wake_default.NEW_INSTALL_WORD].name
    assert ww["names"]["hey_jarvis"] == "Hey Jarvis"
    assert "{wake}" in json.dumps(DOC["start"])


def test_the_wake_word_page_explains_training_your_own() -> None:
    page = next(p for p in DOC["pieces"] if p["id"] == "wake-word")
    text = json.dumps(page, ensure_ascii=False)
    for needed in ("route:settings/wake-words", "22 GB", "32 GB", "20 minutes", "over an hour",
                   "15 or more clips", "**Train**", "**Push to room**", "CC BY-NC-SA 4.0", "**Download**",
                   "doc:docs/LICENSES.md#the-wake-word-trainer"):
        assert needed in text, needed
    start = json.dumps(DOC["start"], ensure_ascii=False)
    assert "node:wake-word" in start, "Start here points at training your own word"


# ── routes ────────────────────────────────────────────────────────────────


def _core_pages() -> set[str]:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    block = re.search(r"window\.DomovoiCore\.pages = \{(.*?)\n    \};", html, re.S).group(1)
    return set(re.findall(r"^\s+(\w+): \(\) => window\.", block, re.M))


def _settings_slugs() -> set[str]:
    src = (STATIC / "settings.jsx").read_text(encoding="utf-8")
    block = re.search(r"const SETTINGS_SECTIONS = \[(.*?)\n\];", src, re.S).group(1)
    return set(re.findall(r"\{ id: '([\w-]+)'", block))


def _music_tabs() -> set[str]:
    src = (STATIC / "music.jsx").read_text(encoding="utf-8")
    block = re.search(r"const MUSIC_PAGE_TABS = \[(.*?)\];", src, re.S).group(1)
    return set(re.findall(r"id: '([\w-]+)'", block))


def _photos_tabs() -> set[str]:
    src = (STATIC / "photos.jsx").read_text(encoding="utf-8")
    block = re.search(r"const PHOTOS_TABS = \[(.*?)\];", src, re.S).group(1)
    return set(re.findall(r"id: '([\w-]+)'", block))


def _app_screens() -> set[str]:
    src = (ANDROID / "ui" / "shell" / "Routes.kt").read_text(encoding="utf-8")
    block = re.search(r"enum class Route\(.*?\) \{(.*?)\n\}", src, re.S).group(1)
    return set(re.findall(r"^\s+(\w+)\(\"", block, re.M))


def _app_settings_tabs() -> set[str]:
    src = (ANDROID / "ui" / "screens" / "settings" / "SettingsScreen.kt").read_text(encoding="utf-8")
    block = re.search(r"enum class SettingsSection\(.*?\) \{(.*?)\n\}", src, re.S).group(1)
    return set(re.findall(r"^\s+\w+\(\"([\w-]+)\",", block, re.M))


def test_every_dashboard_route_exists() -> None:
    pages, slugs, music = _core_pages(), _settings_slugs(), _music_tabs()
    assert "manual" in pages
    assert {"about", "voices", "wake-words", "advanced", "health"} <= slugs  # the parse found them
    for rid, r in DOC["routes"].items():
        if r["dashboard"] is None:
            assert rid.startswith("app/"), f"{rid}: only the app's own routes may lack a dashboard page"
            continue
        parts = r["dashboard"].lstrip("#").split("/")
        assert parts[0] in pages, f"{rid}: no dashboard page #{parts[0]}"
        if parts[0] == "settings":
            assert len(parts) == 2 and parts[1] in slugs, f"{rid}: no Settings tab {parts[1:]}"
        elif parts == ["music", "player"]:
            # Not a tab since 2026-11-12: the expanded player's address,
            # which opens it over Music (player.jsx PLAYER_SHEET_ROUTE).
            assert "const PLAYER_SHEET_ROUTE = 'music/player';" in (STATIC / "player.jsx").read_text(encoding="utf-8")
        elif parts[0] == "music" and len(parts) > 1:
            assert parts[1] in music, f"{rid}: no Music tab {parts[1]}"
        elif parts[0] == "photos" and len(parts) > 1:
            # Photos ▸ People (2026-12-06; the Faces page before)
            assert len(parts) == 2 and parts[1] in _photos_tabs(), f"{rid}: no Photos tab {parts[1:]}"
        else:
            assert len(parts) == 1, rid


def test_every_app_route_exists() -> None:
    screens, tabs = _app_screens(), _app_settings_tabs()
    assert {"Home", "Settings", "Manual"} <= screens and {"about", "rooms", "health"} <= tabs
    for rid, r in DOC["routes"].items():
        app = r["app"]
        if app.get("dashboard"):
            assert r["dashboard"], f"{rid}: the app opens the dashboard, which has no page for it"
            continue
        assert app["screen"] in screens, f"{rid}: no app screen {app['screen']}"
        if "tab" in app:
            assert app["screen"] == "Settings" and app["tab"] in tabs, f"{rid}: no app Settings tab {app['tab']}"


def test_every_settings_tab_a_link_names_is_one_the_dashboard_has() -> None:
    """The manual's "Settings → X" links say the tab's label: it must be
    that tab's label in settings.jsx (the app's own Settings tabs for app/
    routes)."""
    src = (STATIC / "settings.jsx").read_text(encoding="utf-8")
    block = re.search(r"const SETTINGS_SECTIONS = \[(.*?)\n\];", src, re.S).group(1)
    label_of = dict(re.findall(r"\{ id: '([\w-]+)', label: '([^']+)'", block))
    app_src = (ANDROID / "ui" / "screens" / "settings" / "SettingsScreen.kt").read_text(encoding="utf-8")
    app_block = re.search(r"enum class SettingsSection\(.*?\) \{(.*?)\n\}", app_src, re.S).group(1)
    app_label = dict(re.findall(r"^\s+\w+\(\"([\w-]+)\", \"([^\"]+)\"", app_block, re.M))
    # A path names the Settings group first ("Settings → Chat & AI → Models"):
    # the group must be the one that holds the tab (SETTINGS_GROUPS).
    groups = re.search(r"const SETTINGS_GROUPS = \[(.*?)\n\];", src, re.S).group(1)
    group_of = {sec: g_label
                for g_label, secs in re.findall(r"label: '([^']+)'.*?sections: \[([^\]]*)\]", groups, re.S)
                for sec in re.findall(r"'([\w-]+)'", secs)}
    for group, label, rid in re.findall(
            r"\[Settings → ([^\]→]+?) → ([^\]→]+?)(?: →[^\]]*)?\]\(route:([a-z0-9/-]+)\)", _all_text()):
        r = DOC["routes"][rid]
        tab = rid.split("/", 1)[1] if rid.startswith("settings/") else r["app"]["tab"]
        if group not in set(group_of.values()):
            continue  # no group named: the loop below checks the tab
        if rid.startswith("app/"):
            # The app's own groups (SettingsScreen.kt): checked by
            # test_every_settings_path_the_manual_cites_is_a_real_place.
            assert app_label[tab] == label, (label, rid)
            continue
        assert group_of[tab] == group, (group, label, rid)
        want = label_of[tab] if rid.startswith("settings/") else app_label[tab]
        assert want == label, (label, rid)
    for label, rid in re.findall(r"\[Settings → ([^\]→]+?)(?: →[^\]]*)?\]\(route:([a-z0-9/-]+)\)", _all_text()):
        if label in set(group_of.values()):
            continue  # the group; checked above, the tab is the next step
        r = DOC["routes"][rid]
        if rid.startswith("settings/"):
            assert label_of[rid.split("/", 1)[1]] == label, (label, rid)
        elif rid.startswith("app/"):
            assert app_label[r["app"]["tab"]] == label, (label, rid)


def _dashboard_settings_tree() -> dict:
    """The dashboard's Settings as settings.jsx defines them: group label →
    {section label: section id}, and each section's search cards (the
    things a path may name after the section)."""
    src = (STATIC / "settings.jsx").read_text(encoding="utf-8")
    sections = dict(re.findall(
        r"\{ id: '([\w-]+)', label: '([^']+)'",
        re.search(r"const SETTINGS_SECTIONS = \[(.*?)\n\];", src, re.S).group(1)))
    groups = re.search(r"const SETTINGS_GROUPS = \[(.*?)\n\];", src, re.S).group(1)
    tree = {g_label: {sections[sid]: sid for sid in re.findall(r"'([\w-]+)'", secs)}
            for g_label, secs in re.findall(r"label: '([^']+)'.*?sections: \[([^\]]*)\]", groups, re.S)}
    items = re.search(r"const SETTINGS_SEARCH_ITEMS = \[(.*?)\n\];", src, re.S).group(1)
    cards: dict[str, set[str]] = {}
    for label, sid in re.findall(r"label: '([^']+)', section: '([\w-]+)'", items):
        cards.setdefault(sid, set()).add(label)
    return {"groups": tree, "cards": cards}


def _app_settings_tree() -> dict:
    """The app's Settings as SettingsScreen.kt defines them (SettingsGroup,
    SettingsSection): group label → {section label: section key}."""
    src = (ANDROID / "ui" / "screens" / "settings" / "SettingsScreen.kt").read_text(encoding="utf-8")
    gblock = re.search(r"enum class SettingsGroup\(.*?\) \{(.*?)\n\}", src, re.S).group(1)
    group_label = dict(re.findall(r"^\s+(\w+)\(\"[\w-]+\", \"([^\"]+)\"", gblock, re.M))
    sblock = re.search(r"enum class SettingsSection\(.*?\) \{(.*?)\n\}", src, re.S).group(1)
    tree: dict[str, dict[str, str]] = {lbl: {} for lbl in group_label.values()}
    for key, label, grp in re.findall(
            r"^\s+\w+\(\"([\w-]+)\", \"([^\"]+)\", SettingsGroup\.(\w+)", sblock, re.M):
        tree[group_label[grp]][label] = key
    return {"groups": tree, "cards": {}}


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from _strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v)


_PATH_LINK = re.compile(r"\[(Settings → [^\]]+)\]\(route:([a-z0-9/-]+)\)")


def _resolve(path: str, tree: dict) -> tuple[str | None, str | None]:
    """(section id, None) when "Settings → Group[ → Section[ → card…]]"
    is a real place in ``tree`` ("" for a group alone); (None, why) when
    not."""
    steps = [s.strip() for s in path.split("→")]
    assert steps[0] == "Settings", path
    steps = steps[1:]
    if not steps or steps[0] not in tree["groups"]:
        return None, f"no Settings group {steps[:1]} (groups: {sorted(tree['groups'])})"
    sections = tree["groups"][steps[0]]
    if len(steps) == 1:
        return "", None
    if steps[1] not in sections:
        return None, f"no section {steps[1]!r} in {steps[0]} ({sorted(sections)})"
    sid = sections[steps[1]]
    for card in steps[2:]:
        # The app has no parseable list of a section's cards: its steps
        # after the section aren't checked.
        if tree["cards"] and card not in tree["cards"].get(sid, set()):
            return None, f"no {card!r} in {steps[0]} → {steps[1]}"
    return sid, None


def _plain_paths(text: str, tree: dict) -> list[str]:
    """A "Settings → …" outside a link (a phrase's note): the longest run
    of known group and section labels after it."""
    out = []
    for m in re.finditer(r"Settings → ", text):
        rest = text[m.end():]
        group = max((g for g in tree["groups"] if rest.startswith(g)), key=len, default=None)
        if group is None:
            out.append("Settings → " + rest[:30])
            continue
        path = "Settings → " + group
        rest = rest[len(group):]
        if rest.startswith(" → "):
            rest = rest[3:]
            sec = max((s for s in tree["groups"][group] if rest.startswith(s)), key=len, default=None)
            path += " → " + (sec if sec is not None else rest[:30])
        out.append(path)
    return out


def test_every_settings_path_the_manual_cites_is_a_real_place() -> None:
    """Capability finding N16: "Settings → Chat" and "Settings → Phone
    calendars" named places that don't exist (Chat is under Chat & AI,
    Phone calendars under Household). Every "Settings → Group → Section"
    the manual cites must be a group, then a section in that group, taken
    from the Settings definitions themselves (settings.jsx for dashboard
    routes and plain text, SettingsScreen.kt for the app's own routes),
    and the section must be the one the link opens. A step after the
    section must be one of that section's search cards on the dashboard
    (bold UI words after the link aren't part of the path)."""
    dash, app = _dashboard_settings_tree(), _app_settings_tree()
    assert {"Household", "Chat & AI", "System"} <= set(dash["groups"])  # the parse found them
    assert "Phone calendars" in app["groups"]["Household"]
    bad, seen = [], 0
    for text in _strings(DOC):
        for path, rid in _PATH_LINK.findall(text):
            seen += 1
            tree = app if rid.startswith("app/") else dash
            sid, why = _resolve(path, tree)
            if why:
                bad.append(f"{path} ({rid}): {why}")
                continue
            want = DOC["routes"][rid]["app"].get("tab") if rid.startswith("app/") else rid.split("/", 1)[1]
            if sid != want:
                bad.append(f"{path} ({rid}): names {sid or 'a group'}, the link opens {want}")
        for path in _plain_paths(_PATH_LINK.sub("", text), dash):
            seen += 1
            _, why = _resolve(path, dash)
            if why:
                bad.append(f"{path} (no link): {why}")
    assert seen > 50
    assert not bad, "\n".join(bad)


def test_the_settings_path_check_catches_a_wrong_path() -> None:
    dash, app = _dashboard_settings_tree(), _app_settings_tree()
    assert _resolve("Settings → Chat", dash)[1]
    assert _resolve("Settings → Phone calendars", app)[1]
    assert _resolve("Settings → Household → Models", dash)[1]
    assert _resolve("Settings → Household → Phones & browsers → Nope", dash)[1]
    assert _resolve("Settings → Chat & AI → Chat", dash) == ("chat", None)
    assert _resolve("Settings → Household → Phone calendars", app) == ("phone-calendars", None)
    assert _plain_paths("named in Settings → Household → Rooms", dash) == ["Settings → Household → Rooms"]


# ── doc links ─────────────────────────────────────────────────────────────


def _github_anchors(md: str) -> set[str]:
    """GitHub's heading anchors: lower case, punctuation dropped, spaces
    to hyphens, repeats numbered."""
    seen: dict[str, int] = {}
    out = set()
    in_code = False
    for ln in md.splitlines():
        if ln.startswith("```"):
            in_code = not in_code
        if in_code:
            continue
        m = re.match(r"^#{1,6}\s+(.*?)\s*#*\s*$", ln)
        if not m:
            continue
        text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", m.group(1))
        text = re.sub(r"[`*_]", "", text).lower()
        slug = re.sub(r"[^\w\- ]", "", text).replace(" ", "-")
        n = seen.get(slug, 0)
        seen[slug] = n + 1
        out.add(slug if n == 0 else f"{slug}-{n}")
    return out


def test_every_doc_link_and_heading_exists() -> None:
    targets = set(re.findall(r"\]\(doc:([^)]+)\)", _all_text()))
    targets |= {p["more"]["target"][4:] for p in _pages() if "more" in p}
    assert len(targets) > 30
    for t in sorted(targets):
        path, _, anchor = t.partition("#")
        f = REPO / path
        assert f.is_file(), f"doc link to a missing file: {t}"
        if anchor:
            assert anchor in _github_anchors(f.read_text(encoding="utf-8")), f"doc link to a missing heading: {t}"


# ── release notes ↔ manual ────────────────────────────────────────────────
#
# Every entry above the newest released version in docs/RELEASE_NOTES.md ends
# its FIRST line with one marker, a comment GitHub doesn't show:
#     <!-- manual: talk -->            the manual page(s) that cover it
#     <!-- manual: none (why) -->      no manual change, and why
# Released sections are left as they are.

NOTES = REPO / "docs" / "RELEASE_NOTES.md"
_RELEASED = re.compile(r"## \d{4}-\d\d-\d\d — \d+\.\d+\.\d+(?:-rc\d+)?(?::|\s*$)")
_ENTRY = re.compile(r"(?:[*+-]|\d+\.)\s")
_ANY_MARKER = re.compile(r"<!--\s*manual\b", re.IGNORECASE)
_MARKER = re.compile(r"<!-- manual: (?P<value>(?:(?!-->).)*?) -->\s*$")
_HOW = ("end its first line with <!-- manual: PAGE --> (PAGE is a piece id in web/static/manual-content.json, "
        "or several with commas) or <!-- manual: none (why no manual change) -->")


def _manual_pages() -> set[str]:
    return {"start", *(p["id"] for p in DOC["pieces"])}


def _marker_problem(first_line: str, pages: set[str]) -> str | None:
    found = len(_ANY_MARKER.findall(first_line))
    if not found:
        return f"no manual marker: {_HOW}"
    if found > 1:
        return "two manual markers: keep one, and separate several pages with commas"
    m = _MARKER.search(first_line)
    if not m:
        return f"the manual marker is mistyped or not at the end of the line: {_HOW}"
    value = m.group("value").strip()
    if value == "none" or value.startswith(("none ", "none(")):
        why = re.fullmatch(r"none \((?P<why>.*)\)", value)
        if not why or len(why.group("why").split()) < 2:
            return "\"none\" needs a reason of a few words: <!-- manual: none (why no manual change) -->"
        return None
    unknown = [a for a in (part.strip() for part in value.split(",")) if a not in pages]
    if unknown:
        return (f"no such manual page: {', '.join(repr(a) for a in unknown)}. The pages are: "
                f"{', '.join(sorted(pages))}")
    return None


def _notes_problems(notes: str, pages: set[str]) -> list[str]:
    """What is wrong with the entries above the newest released version."""
    problems: list[str] = []
    entry = 0            # the line number of the entry being read, 0: none
    in_section = highlights = False

    def bad(number: int, line: str, why: str) -> None:
        problems.append(f"docs/RELEASE_NOTES.md line {number} ({line.strip()[:60]!r}): {why}")

    for number, line in enumerate(notes.splitlines(), 1):
        if _RELEASED.match(line):
            break
        bare = re.sub(r"`[^`]*`", "", line)     # a marker quoted in `code` is only text
        if line.startswith("## "):
            in_section, highlights, entry = True, False, 0
            if "unreleased" not in line.lower():
                bad(number, line, "a section above the newest version must be called \"## Unreleased\"")
        elif line.startswith("#"):
            entry = 0
            highlights = line.lstrip("#").strip() == "Highlights"   # the release's own three lines
        elif _ENTRY.match(line):
            entry = number
            if not in_section:
                bad(number, line, "an entry goes under \"## Unreleased\"")
            elif not highlights:
                why = _marker_problem(bare, pages)
                if why:
                    bad(number, line, why)
        elif line[:1] in (" ", "\t") and entry:
            if _ANY_MARKER.search(bare):
                bad(number, line, f"the manual marker belongs at the end of the entry's first line (line {entry})")
        elif line.strip():
            if _ANY_MARKER.search(bare):
                bad(number, line, "the manual marker belongs at the end of an entry's first line, not on its own")
            elif in_section and not line.startswith("<!--"):
                entry = 0
                bad(number, line, "write each entry as a \"* \" bullet, with its other lines indented")
    return problems


def test_every_unreleased_release_note_names_its_manual_page() -> None:
    problems = _notes_problems(NOTES.read_text(encoding="utf-8"), _manual_pages())
    assert not problems, (
        "Release notes and the manual (docs/CONTRIBUTING.md). Add or change the manual "
        "(scripts/manual/manual.md, then python scripts/manual/build_manual.py), and mark the entry:\n"
        + "\n".join(problems)
    )


_FIXTURE = """# Release notes

Newest first.

## Unreleased

{entries}

## 2026-12-19 — 1.6.1

* An old entry, released before the rule.
"""


def _fixture_problems(entries: str) -> list[str]:
    return _notes_problems(_FIXTURE.format(entries=entries), {"talk", "rooms"})


@pytest.mark.parametrize("entries", [
    "",
    "* **A change.** <!-- manual: talk -->",
    "- **A change** that wraps <!-- manual: talk, rooms -->\n  onto a second line.\n\n  And a paragraph.\n  - A sub-point.",
    "* **A CI change.** <!-- manual: none (only our test runs change) -->",
    "* Writing `<!-- manual: x -->` in code is just text. <!-- manual: talk -->",
    "### Operator notes\n\n* **A change.** <!-- manual: rooms -->\n\n### Highlights\n\n- A highlight line",
])
def test_the_release_notes_check_accepts(entries: str) -> None:
    assert _fixture_problems(entries) == []


@pytest.mark.parametrize(("entries", "says"), [
    ("* **A change.**", "no manual marker"),
    ("* **A change.** <!-- manual: kitchen-sink -->", "no such manual page: 'kitchen-sink'"),
    ("* **A change.** <!-- manual: talk, nowhere -->", "no such manual page: 'nowhere'"),
    ("* **A change.** <!-- manual: none -->", "needs a reason"),
    ("* **A change.** <!-- manual: none () -->", "needs a reason"),
    ("* **A change.** <!-- manual: none (internal) -->", "needs a reason"),
    ("* **A change.** <!-- manual:  -->", "no such manual page"),
    ("* **A change.** <!--manual talk-->", "mistyped"),
    ("* **A change.** <!-- Manual: talk -->", "mistyped"),
    ("* **A change.** <!-- manual: talk", "mistyped"),
    ("* **A change.** <!-- manual: talk --> and more words", "mistyped"),
    ("* **A change.** <!-- manual: talk --> <!-- manual: rooms -->", "two manual markers"),
    ("* **A change**\n  that wraps. <!-- manual: talk -->", "end of the entry's first line"),
    ("* **A change.** <!-- manual: talk -->\n  More. <!-- manual: rooms -->", "end of the entry's first line"),
    ("<!-- manual: talk -->\n* **A change.**", "not on its own"),
    ("A change written as a paragraph. <!-- manual: talk -->", "belongs at the end of an entry's first line"),
    ("A change written as a paragraph.", "as a \"* \" bullet"),
])
def test_the_release_notes_check_catches(entries: str, says: str) -> None:
    assert any(says in p for p in _fixture_problems(entries)), _fixture_problems(entries)


def test_the_release_notes_check_stops_at_the_newest_version_only() -> None:
    dated = "# Release notes\n\n## 2026-12-30 — A change with its own heading\n\n* **It.**\n\n## 2026-12-19 — 1.6.1\n"
    assert any("## Unreleased" in p for p in _notes_problems(dated, {"talk"}))
    released = "# Release notes\n\n## 2027-01-02 — 1.7.0\n\n* **Released.**\n\n## Unreleased\n\n* Old.\n"
    assert _notes_problems(released, {"talk"}) == []


# ── phrases ───────────────────────────────────────────────────────────────

PHRASES = [p for p in _phrases() if not p.get("then")]


@pytest.mark.parametrize("p", PHRASES, ids=[p["text"] for p in PHRASES])
def test_the_phrase_reaches_the_handler_the_manual_claims(p) -> None:
    said = p.get("try", p["text"])
    plan = plan_route(said)
    winner = plan.handler.name if plan else None
    if p.get("pending"):
        # Behaviour another branch is building: it doesn't reach its handler
        # yet. Once it does, the mark (and the page's "coming" pill) goes.
        if winner == p["handler"]:
            pytest.fail(f"{said!r} now reaches {winner!r} by its fast path: drop its pending mark "
                        "in scripts/manual/build_manual.py and rebuild the content file")
        pytest.xfail(f"waits for {p['pending']} (today: {winner or 'no fast path'})")
    if p.get("plugin"):
        if p["handler"] not in HANDLER_BY_NAME:
            assert winner is None, f"a core fast path ({winner!r}) took the {p['plugin']} plugin's phrase {said!r}"
            pytest.skip(f"the {p['plugin']} plugin's handler; its own tests route it")
    if p["path"] == "fast":
        assert winner == p["handler"], f"{said!r} routes to {winner!r}, the manual says {p['handler']!r}"
    elif p["path"] == "llm":
        # Marked: the tool model picks it. No other handler's fast path may take it.
        assert p["handler"] in HANDLER_BY_NAME
        assert winner in (None, p["handler"]), f"{winner!r}'s fast path takes {said!r}"
    else:
        assert p["path"] == "qa" and p["handler"] is None
        assert winner is None, f"{winner!r}'s fast path takes the question {said!r}"


def test_every_claimed_core_handler_exists() -> None:
    for p in PHRASES:
        if p.get("pending") or p.get("plugin") or p["handler"] is None:
            continue
        assert p["handler"] in HANDLER_BY_NAME, p


def test_the_home_hint_phrase_works_on_a_fresh_install() -> None:
    """Home's first-run hint shows Start here's first phrase (web home.jsx,
    the app's HomeModels.kt). On a fresh install it must work: a core
    handler's fast path that needs no internet and no room or library."""
    first = next(b for b in DOC["start"]["blocks"] if b["type"] == "say")["phrases"][0]
    assert first["path"] == "fast" and not first.get("pending") and not first.get("plugin")
    handler = HANDLER_BY_NAME[first["handler"]]
    assert handler.requires_network == "no"
    assert plan_route(first["text"]).handler.name == first["handler"] == "timer"
    home = (STATIC / "home.jsx").read_text(encoding="utf-8")
    assert f"'{first['text']}'" in home, "home.jsx's fallback is Start here's first phrase"
    models = (ANDROID / "ui" / "screens" / "home" / "HomeModels.kt").read_text(encoding="utf-8")
    assert f'"{first["text"]}"' in models


# ── the feature table's offline fallback ──────────────────────────────────


def test_the_static_label_table_names_every_core_handler() -> None:
    """GET /api/capabilities/manual falls back to the web's static label
    table when the core is down and nothing is cached; a handler missing
    from it vanishes from the manual's feature list (music_alias did)."""
    from domovoi.handlers import HANDLERS
    from web.backend.api.capabilities import CORE_HANDLER_DISPLAY

    table = {h["name"]: (h["label"], h["tone"]) for h in CORE_HANDLER_DISPLAY}
    core = {h.name: (h.display.label, h.display.tone) for h in HANDLERS}
    assert table == core


def test_chat_mode_is_listed_only_while_it_is_on() -> None:
    """Chat mode answers only while chat mode is enabled (off by default):
    the live feature list leaves it out unless the server says it is on
    (GET /api/capabilities features.chat). Double-Check likewise needs the
    household's AI features (features.ai: a fact-check is the model reading
    the search results)."""
    assert DOC["handler_needs_feature"] == {"chat_mode": "chat", "double_check": "ai"}
    from web.backend.api.capabilities import _features

    assert "chat" in _features() and "ai" in _features()
    assert "handler_needs_feature" in (STATIC / "manual.jsx").read_text(encoding="utf-8")
