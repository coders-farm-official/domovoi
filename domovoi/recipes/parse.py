"""A recipe out of a web page or Cooklang text (1.6.0, cooking mode).

Standard library only, and no app import: this module also runs inside the
parse child (:mod:`domovoi.recipes.worker`), which is killed if a page
makes it slow.

Web pages. Most recipe sites describe the recipe for search engines as
schema.org ``Recipe`` data, and that is all that is read here:

* JSON-LD first: every ``<script type="application/ld+json">`` block,
  found with a linear scan (no HTML parser), parsed as JSON; the ``Recipe``
  is looked for at the top, in an array, in ``@graph``, or nested (a
  ``WebPage``'s ``mainEntity``), and ``@type`` may be a list
  (``["Recipe", "NewsArticle"]``) or prefixed (``schema:Recipe``);
* microdata second (``itemscope itemtype=".../Recipe"``), for older pages,
  read with :class:`html.parser.HTMLParser` (in the child, so a page that
  makes the parser slow is stopped).

From the ``Recipe``: its name, description, ``recipeIngredient`` (or the
older ``ingredients``), ``recipeInstructions`` (a string, a list of
strings, ``HowToStep`` items, ``HowToSection`` groups with their names
kept, an ``ItemList``), ``recipeYield``, ``prepTime`` / ``cookTime`` /
``totalTime`` (ISO-8601 durations such as ``PT1H30M``), ``author``,
``publisher`` (the site's name) and ``image``. HTML inside the text is
reduced to plain text. A page with neither ingredients nor steps has no
recipe: :func:`recipe_from_html` returns None and the caller says so. No
model ever fills a gap.

Cooklang (https://cooklang.org) text is read by :func:`parse_cooklang`, a
small parser of our own (no library): ``@ingredient{qty%unit}``,
``#cookware{}``, ``~timer{qty%unit}``, ``>> key: value`` and front-matter
metadata, ``-- comments``, ``[- block comments -]``, ``= Section =``
headings, and one step per paragraph.

:func:`step_duration` finds the time a step names ("bake for 25 minutes",
"simmer 10 to 15 minutes": the shorter) for the timer offer.
"""

from __future__ import annotations

import html as html_lib
import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Iterable
from urllib.parse import urljoin, urlsplit

TITLE_MAX = 200
DESCRIPTION_MAX = 2000
INGREDIENT_MAX = 500
STEP_MAX = 2000
SECTION_MAX = 120
LIST_MAX = 200
SHORT_MAX = 200          # servings, author, site name
URL_MAX = 2000
NOTES_MAX = 4000

#: A step's timer offer: at least a minute, at most twelve hours.
TIMER_MIN_S = 60
TIMER_MAX_S = 12 * 3600

#: JSON-LD blocks read from one page, and their nodes walked.
_MAX_BLOCKS = 50
_MAX_NODES = 2000
_MAX_DEPTH = 8


@dataclass
class Recipe:
    title: str
    ingredients: list[str] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)   # {"text", "section"}
    description: str = ""
    servings: str | None = None
    prep_s: int | None = None
    cook_s: int | None = None
    total_s: int | None = None
    source_url: str | None = None
    site_name: str | None = None
    author: str | None = None
    image_url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title, "ingredients": list(self.ingredients),
            "steps": [dict(s) for s in self.steps], "description": self.description,
            "servings": self.servings, "prep_s": self.prep_s, "cook_s": self.cook_s,
            "total_s": self.total_s, "source_url": self.source_url, "site_name": self.site_name,
            "author": self.author, "image_url": self.image_url,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Recipe":
        return cls(
            title=str(d.get("title") or ""), ingredients=list(d.get("ingredients") or []),
            steps=[dict(s) for s in d.get("steps") or []], description=str(d.get("description") or ""),
            servings=d.get("servings"), prep_s=d.get("prep_s"), cook_s=d.get("cook_s"),
            total_s=d.get("total_s"), source_url=d.get("source_url"), site_name=d.get("site_name"),
            author=d.get("author"), image_url=d.get("image_url"),
        )


# ─── Text ───────────────────────────────────────────────────────────────────

_TAG_RE = re.compile(r"<[^<>]{0,2000}>")
_BLOCK_END_RE = re.compile(r"<\s*(?:br\s*/?|/\s*(?:p|li|div|h[1-6]|ol|ul|tr))\s*>", re.I)
_WS_RE = re.compile(r"[ \t\r\f\v   ]+")
_SPACE_BEFORE_PUNCT_RE = re.compile(r" ([.,;:!?])(?=\s|$)")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# "1.", "1)", "Step 1:", "STEP 1 -" leading a step: the house says "Step 1 of 8" itself.
_STEP_NUMBER_RE = re.compile(r"^(?:step\s*)?\d{1,3}\s*[.):\-–]\s*(?=\S)|^step\s*\d{1,3}\s*$", re.I)


def clean_text(value: Any, limit: int = STEP_MAX) -> str:
    """``value`` as one line of plain text: tags dropped, entities read,
    whitespace collapsed, control characters gone, at most ``limit``."""
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        return ""
    s = _TAG_RE.sub(" ", value)
    s = html_lib.unescape(s)
    s = _TAG_RE.sub(" ", s)          # an escaped tag ("&lt;p&gt;") in the data
    s = _CONTROL_RE.sub(" ", s).replace("\n", " ")
    s = _WS_RE.sub(" ", s).strip()
    s = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", s)     # "<b>8 minutes</b>." left "8 minutes ."
    if len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


def _lines(value: str) -> list[str]:
    """A block of text (maybe HTML) as its non-empty lines."""
    s = _BLOCK_END_RE.sub("\n", value)
    s = _TAG_RE.sub(" ", s)
    s = html_lib.unescape(s)
    out = []
    for line in re.split(r"[\r\n]+", s):
        t = clean_text(line)
        if t:
            out.append(t)
    return out


def _strip_step_number(text: str) -> str:
    return _STEP_NUMBER_RE.sub("", text).strip()


# ─── ISO-8601 durations ─────────────────────────────────────────────────────

_ISO_RE = re.compile(
    r"^P(?:(?P<w>\d+(?:\.\d+)?)W)?(?:(?P<d>\d+(?:\.\d+)?)D)?"
    r"(?:T(?:(?P<h>\d+(?:\.\d+)?)H)?(?:(?P<m>\d+(?:\.\d+)?)M)?(?:(?P<s>\d+(?:\.\d+)?)S)?)?$",
    re.I,
)
_LOOSE_RE = re.compile(
    r"^(?:(?P<h>\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours))?\s*,?\s*(?:and\s*)?"
    r"(?:(?P<m>\d+)\s*(?:m|min|mins|minute|minutes))?$",
    re.I,
)


def parse_duration(value: Any) -> int | None:
    """Seconds in an ISO-8601 duration (``PT1H30M``, ``P0DT0H20M``,
    ``PT90M``), or a plain "1 hr 30 mins"; None for nothing, zero, or more
    than a week (no recipe step takes longer; a bad value does)."""
    if isinstance(value, list):
        value = next((v for v in value if isinstance(v, str)), None)
    if not isinstance(value, str):
        return None
    v = value.strip()
    if not v or len(v) > 40:
        return None
    m = _ISO_RE.match(v)
    if m and v.upper() not in ("P", "PT"):
        secs = (float(m.group("w") or 0) * 7 * 86400 + float(m.group("d") or 0) * 86400
                + float(m.group("h") or 0) * 3600 + float(m.group("m") or 0) * 60 + float(m.group("s") or 0))
    else:
        m = _LOOSE_RE.match(v)
        if not m or not (m.group("h") or m.group("m")):
            return None
        secs = float(m.group("h") or 0) * 3600 + float(m.group("m") or 0) * 60
    secs = int(round(secs))
    if secs <= 0 or secs > 7 * 86400:
        return None
    return secs


# ─── A step's own time, for the timer offer ─────────────────────────────────

_SMALL = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20,
    "twenty-five": 25, "thirty": 30, "forty": 40, "forty-five": 45, "fifty": 50, "sixty": 60,
    "ninety": 90,
}
_NUM = r"(?:\d{1,3}(?:\.\d)?|" + "|".join(sorted((re.escape(k) for k in _SMALL), key=len, reverse=True)) + r")"
_RANGE = rf"(?P<a>{_NUM})(?:\s*(?:-|–|to|or)\s*(?P<b>{_NUM}))?"
_UNIT = r"(?P<unit>hours?|hrs?|minutes?|mins?|seconds?|secs?)\b"
_STEP_TIME_RE = re.compile(
    rf"\b{_RANGE}\s*{_UNIT}"
    rf"(?:\s*(?:and\s*)?(?P<m2>\d{{1,2}}|{'|'.join(re.escape(k) for k in ('fifteen', 'thirty', 'forty-five', 'ten', 'twenty'))})"
    r"\s*(?:minutes?|mins?)\b)?",
    re.I,
)
_HALF_HOUR_RE = re.compile(r"\b(?:half an hour|half-hour|1/2 hour)\b", re.I)


def _num(word: str | None) -> float | None:
    if word is None:
        return None
    w = word.lower()
    if w in _SMALL:
        return float(_SMALL[w])
    try:
        return float(w)
    except ValueError:
        return None


def step_duration(text: str) -> int | None:
    """Seconds of the first time ``text`` names ("bake for 25 minutes",
    "1 hour and 15 minutes", "10 to 15 minutes": the shorter, so nothing
    burns), or None, or when it is under a minute or over twelve hours."""
    t = (text or "")[:STEP_MAX]
    m = _STEP_TIME_RE.search(t)
    half = _HALF_HOUR_RE.search(t)
    secs: float | None = None
    if half and (m is None or half.start() <= m.start()):
        secs = 1800
    elif m:
        a = _num(m.group("a"))
        if a is not None:
            unit = m.group("unit").lower()
            mult = 3600 if unit.startswith("h") else 60 if unit.startswith("m") else 1
            secs = a * mult
            if mult == 3600 and m.group("m2"):
                extra = _num(m.group("m2"))
                secs += (extra or 0) * 60
    if secs is None:
        return None
    s = int(round(secs))
    return s if TIMER_MIN_S <= s <= TIMER_MAX_S else None


# ─── JSON-LD ────────────────────────────────────────────────────────────────

_LD_OPEN_RE = re.compile(
    r"<script\b[^<>]{0,500}?\btype\s*=\s*[\"']?\s*application/ld\+json\s*[\"']?[^<>]{0,500}?>", re.I)
_SCRIPT_CLOSE_RE = re.compile(r"</script\s*>", re.I)


def jsonld_blocks(page: str) -> list[str]:
    """The text of each JSON-LD block of ``page``, in order (at most
    :data:`_MAX_BLOCKS`). A linear scan: no HTML parser."""
    out: list[str] = []
    pos = 0
    while len(out) < _MAX_BLOCKS:
        m = _LD_OPEN_RE.search(page, pos)
        if m is None:
            break
        end = _SCRIPT_CLOSE_RE.search(page, m.end())
        if end is None:
            out.append(page[m.end():])
            break
        out.append(page[m.end():end.start()])
        pos = end.end()
    return out


def _load_json(raw: str) -> Any:
    s = raw.strip()
    for wrap in (("<!--", "-->"), ("<![CDATA[", "]]>"), ("//<![CDATA[", "//]]>")):
        if s.startswith(wrap[0]) and s.endswith(wrap[1]):
            s = s[len(wrap[0]): -len(wrap[1])].strip()
    try:
        return json.loads(s, strict=False)
    except ValueError:
        # A trailing comma before ] or } (hand-written blocks have them).
        try:
            return json.loads(re.sub(r",\s*([\]}])", r"\1", s), strict=False)
        except ValueError:
            return None


def _types(node: dict[str, Any]) -> list[str]:
    t = node.get("@type")
    if isinstance(t, str):
        t = [t]
    if not isinstance(t, list):
        return []
    out = []
    for x in t:
        if isinstance(x, str):
            x = x.strip()
            out.append(re.split(r"[/:#]", x)[-1].lower())
    return out


def _is_type(node: Any, name: str) -> bool:
    return isinstance(node, dict) and name.lower() in _types(node)


def recipe_nodes(data: Any) -> list[dict[str, Any]]:
    """Every ``Recipe`` object in a parsed JSON-LD value, outermost first:
    at the top, in an array, in ``@graph``, or nested (a ``WebPage``'s
    ``mainEntity``). Bounded in depth and size."""
    found: list[dict[str, Any]] = []
    seen = 0

    def walk(v: Any, depth: int) -> None:
        nonlocal seen
        seen += 1
        if seen > _MAX_NODES or depth > _MAX_DEPTH:
            return
        if isinstance(v, list):
            for x in v:
                walk(x, depth + 1)
        elif isinstance(v, dict):
            if _is_type(v, "Recipe"):
                found.append(v)
                return
            for key, x in v.items():
                if isinstance(x, (dict, list)) and key not in ("@context",):
                    walk(x, depth + 1)

    walk(data, 0)
    return found


def _first_str(v: Any, keys: Iterable[str] = ("name",)) -> str:
    """A name out of a string, an object (``name``) or a list of either."""
    if isinstance(v, str):
        return clean_text(v, SHORT_MAX)
    if isinstance(v, dict):
        for k in keys:
            s = _first_str(v.get(k), ())
            if s:
                return s
        return ""
    if isinstance(v, list):
        names = [n for n in (_first_str(x, keys) for x in v[:10]) if n]
        return clean_text(", ".join(dict.fromkeys(names)), SHORT_MAX)
    return ""


def _image_url(v: Any, base: str | None) -> str | None:
    url = None
    if isinstance(v, str):
        url = v
    elif isinstance(v, dict):
        url = v.get("url") or v.get("contentUrl") or v.get("@id")
        if isinstance(url, list):
            url = next((u for u in url if isinstance(u, str)), None)
    elif isinstance(v, list):
        for x in v[:10]:
            got = _image_url(x, base)
            if got:
                return got
        return None
    if not isinstance(url, str):
        return None
    url = url.strip()
    if base:
        try:
            url = urljoin(base, url)
        except ValueError:
            return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname or len(url) > URL_MAX:
        return None
    return url


def _ingredients(v: Any) -> list[str]:
    out: list[str] = []
    if isinstance(v, str):
        items: list[Any] = _lines(v)
    elif isinstance(v, list):
        items = v
    else:
        return out
    for x in items:
        if isinstance(x, dict):
            x = x.get("text") or x.get("name")
        t = clean_text(x, INGREDIENT_MAX)
        if t:
            out.append(t)
        if len(out) >= LIST_MAX:
            break
    return out


def _steps(v: Any, section: str | None = None, out: list[dict[str, Any]] | None = None,
           depth: int = 0) -> list[dict[str, Any]]:
    """``recipeInstructions`` as ``[{"text", "section"}]`` in order."""
    out = [] if out is None else out
    if depth > 6 or len(out) >= LIST_MAX:
        return out

    def add(text: str) -> None:
        t = _strip_step_number(clean_text(text, STEP_MAX))
        if t and len(out) < LIST_MAX:
            out.append({"text": t, "section": section})

    if isinstance(v, str):
        for line in _lines(v):
            add(line)
    elif isinstance(v, list):
        for x in v:
            _steps(x, section, out, depth + 1)
    elif isinstance(v, dict):
        if _is_type(v, "HowToTip"):
            return out
        sub = v.get("itemListElement")
        if _is_type(v, "HowToSection") or (sub is not None and not _is_type(v, "HowToStep")):
            name = clean_text(v.get("name"), SECTION_MAX) or section
            if sub is None:
                sub = v.get("steps") or v.get("recipeInstructions")
            if _is_type(v, "ItemList") and not _is_type(v, "HowToSection"):
                name = section
            _steps(sub, name or None, out, depth + 1)
        else:
            text = v.get("text")
            if isinstance(text, list):
                text = " ".join(t for t in text if isinstance(t, str))
            if not (isinstance(text, str) and text.strip()):
                text = v.get("name") or v.get("description")
            if isinstance(text, str) and text.strip():
                add(text)
            elif sub is not None:
                _steps(sub, section, out, depth + 1)
    return out


def _servings(v: Any) -> str | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        n = int(v) if float(v).is_integer() else v
        return f"{n} servings"
    if isinstance(v, str):
        s = clean_text(v, SHORT_MAX)
        if re.fullmatch(r"\d{1,3}", s):
            return f"{s} servings"
        return s or None
    if isinstance(v, list):
        options = [s for s in (_servings(x) for x in v[:10]) if s]
        if not options:
            return None
        # ["4", "4 servings"]: the one that says what it counts.
        return max(options, key=lambda s: (not re.fullmatch(r"\d+ servings", s), len(s)))
    return None


def recipe_from_node(node: dict[str, Any], *, page_url: str | None = None, site_name: str | None = None,
                     page_title: str | None = None) -> Recipe | None:
    """A :class:`Recipe` from one schema.org ``Recipe`` object (JSON-LD,
    or microdata shaped like it); None when it has neither ingredients
    nor steps."""
    ingredients = _ingredients(node.get("recipeIngredient") or node.get("ingredients"))
    steps = _steps(node.get("recipeInstructions"))
    if not ingredients and not steps:
        return None
    title = (clean_text(node.get("name"), TITLE_MAX) or clean_text(node.get("headline"), TITLE_MAX)
             or clean_text(page_title, TITLE_MAX) or "Untitled recipe")
    publisher = _first_str(node.get("publisher"))
    return Recipe(
        title=title,
        ingredients=ingredients,
        steps=steps,
        description=clean_text(node.get("description"), DESCRIPTION_MAX),
        servings=_servings(node.get("recipeYield") or node.get("yield")),
        prep_s=parse_duration(node.get("prepTime")),
        cook_s=parse_duration(node.get("cookTime")),
        total_s=parse_duration(node.get("totalTime")),
        source_url=page_url,
        site_name=publisher or site_name or site_of(page_url),
        author=_first_str(node.get("author")) or None,
        image_url=_image_url(node.get("image") or node.get("thumbnailUrl"), page_url),
    )


def site_of(url: str | None) -> str | None:
    """The site's host as a person reads it ("example.com"), or None."""
    try:
        host = (urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return None
    if host.startswith("www."):
        host = host[4:]
    return host or None


# ─── The page's own name and title ──────────────────────────────────────────

_META_RE = re.compile(r"<meta\b[^<>]{0,1000}>", re.I)
_ATTR_RE = re.compile(r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""")
_TITLE_RE = re.compile(r"<title\b[^<>]{0,200}>([^<]{0,500})</title", re.I)


def _attrs(tag: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in _ATTR_RE.finditer(tag):
        out.setdefault(m.group(1).lower(), html_lib.unescape(m.group(2) or m.group(3) or m.group(4) or ""))
    return out


def page_meta(page: str) -> dict[str, str]:
    """``og:site_name``, ``og:title`` and ``<title>`` of ``page`` (the first
    256 KiB, where a page's head is)."""
    head = page[: 256 * 1024]
    out: dict[str, str] = {}
    for m in _META_RE.finditer(head):
        a = _attrs(m.group(0))
        key = (a.get("property") or a.get("name") or "").lower()
        if key in ("og:site_name", "og:title", "application-name") and key not in out:
            v = clean_text(a.get("content"), SHORT_MAX)
            if v:
                out[key] = v
    t = _TITLE_RE.search(head)
    if t:
        out["title"] = clean_text(t.group(1), TITLE_MAX)
    return out


# ─── Microdata ──────────────────────────────────────────────────────────────

_VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param",
                   "source", "track", "wbr"})
_BLOCK_TAGS = frozenset({"p", "li", "div", "ol", "ul", "section", "br", "h1", "h2", "h3", "h4", "h5", "h6", "tr"})
_VALUE_ATTR = {"meta": "content", "img": "src", "link": "href", "a": "href", "time": "datetime",
               "data": "value", "meter": "value", "source": "src", "audio": "src", "video": "src"}


class _Microdata(HTMLParser):
    """Every top-level ``itemscope`` of a page, as nested dicts:
    ``{"@type": ..., prop: [values]}``. Best effort: unclosed tags close at
    their parent's end."""

    MAX_SCOPES = 500

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.roots: list[dict[str, Any]] = []
        # Open elements: [tag, scope or None, (prop names, text parts) or None]
        self.stack: list[list[Any]] = []
        self.scopes = 0

    def _scope(self) -> dict[str, Any] | None:
        for entry in reversed(self.stack):
            if entry[1] is not None:
                return entry[1]
        return None

    def _put(self, scope: dict[str, Any] | None, props: list[str], value: Any) -> None:
        if scope is None:
            return
        for p in props:
            scope.setdefault(p, []).append(value)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        props = (a.get("itemprop") or "").split()
        parent = self._scope()
        scope = None
        capture = None
        if "itemscope" in a and self.scopes < self.MAX_SCOPES:
            self.scopes += 1
            types = (a.get("itemtype") or "").split()
            scope = {"@type": [t.rstrip("/").rsplit("/", 1)[-1] for t in types]}
            if props and parent is not None:
                self._put(parent, props, scope)
            elif parent is None:
                self.roots.append(scope)
        elif props and parent is not None:
            attr = _VALUE_ATTR.get(tag)
            if "content" in a:
                self._put(parent, props, a["content"])
            elif attr and attr in a:
                self._put(parent, props, a[attr])
            elif tag not in _VOID:
                capture = (props, [])
        if tag in _BLOCK_TAGS:
            self._newline()
        if tag in _VOID:
            return
        self.stack.append([tag, scope, capture])

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID and self.stack and self.stack[-1][0] == tag:
            self._pop()

    def _pop(self) -> None:
        tag, scope, capture = self.stack.pop()
        if capture is not None:
            props, parts = capture
            text = "".join(parts)
            target = self._scope()
            self._put(target, props, text)
            # Text belongs to the enclosing captures too.
            outer = self._capture()
            if outer is not None:
                outer.append(text)

    def handle_endtag(self, tag: str) -> None:
        if not any(e[0] == tag for e in self.stack):
            return
        if tag in _BLOCK_TAGS:
            self._newline()
        while self.stack:
            if self.stack[-1][0] == tag:
                self._pop()
                return
            self._pop()

    def _capture(self) -> list[str] | None:
        for entry in reversed(self.stack):
            if entry[2] is not None:
                return entry[2][1]
        return None

    def _newline(self) -> None:
        parts = self._capture()
        if parts is not None:
            parts.append("\n")

    def handle_data(self, data: str) -> None:
        parts = self._capture()
        if parts is not None:
            parts.append(data)

    def close(self) -> None:
        super().close()
        while self.stack:
            self._pop()


def _flatten_micro(scope: dict[str, Any], depth: int = 0) -> dict[str, Any]:
    """A microdata scope shaped like JSON-LD: one value where there is one."""
    out: dict[str, Any] = {"@type": scope.get("@type") or []}
    for k, values in scope.items():
        if k == "@type":
            continue
        vals = [(_flatten_micro(v, depth + 1) if isinstance(v, dict) and depth < 6 else v) for v in values]
        if k in ("recipeIngredient", "ingredients", "recipeInstructions", "itemListElement", "step"):
            out[k] = vals
        else:
            out[k] = vals[0] if len(vals) == 1 else vals
    if "step" in out and "itemListElement" not in out:
        out["itemListElement"] = out.pop("step")
    return out


def microdata_recipes(page: str) -> list[dict[str, Any]]:
    """The microdata ``Recipe`` items of ``page``, shaped like JSON-LD."""
    if not re.search(r"itemscope", page, re.I):
        return []
    p = _Microdata()
    try:
        p.feed(page)
        p.close()
    except Exception:  # noqa: BLE001 — a page the parser chokes on has no microdata for us
        pass
    found: list[dict[str, Any]] = []

    def walk(scope: Any, depth: int) -> None:
        if not isinstance(scope, dict) or depth > _MAX_DEPTH:
            return
        if "recipe" in [t.lower() for t in scope.get("@type") or []]:
            found.append(_flatten_micro(scope))
            return
        for k, values in scope.items():
            if k != "@type":
                for v in values:
                    walk(v, depth + 1)

    for root in p.roots:
        walk(root, 0)
    return found


# ─── A page ─────────────────────────────────────────────────────────────────


def _best(recipes: list[Recipe]) -> Recipe | None:
    """The fullest recipe of a page (a page may also describe a related one)."""
    if not recipes:
        return None
    return max(recipes, key=lambda r: (bool(r.ingredients) and bool(r.steps), len(r.steps) + len(r.ingredients)))


def recipe_from_html(page: str, page_url: str | None = None, *, microdata: bool = True) -> Recipe | None:
    """The recipe on a web page, from its JSON-LD (then microdata), or None."""
    meta = page_meta(page)
    site = meta.get("og:site_name") or meta.get("application-name")
    title = meta.get("og:title") or meta.get("title")
    candidates: list[Recipe] = []
    for raw in jsonld_blocks(page):
        data = _load_json(raw)
        if data is None:
            continue
        for node in recipe_nodes(data):
            r = recipe_from_node(node, page_url=page_url, site_name=site, page_title=title)
            if r is not None:
                candidates.append(r)
    best = _best(candidates)
    if best is not None or not microdata:
        return best
    for node in microdata_recipes(page):
        r = recipe_from_node(node, page_url=page_url, site_name=site, page_title=title)
        if r is not None:
            candidates.append(r)
    return _best(candidates)


# ─── Cooklang ───────────────────────────────────────────────────────────────

_CL_LINE_COMMENT_RE = re.compile(r"--.*$", re.M)
_CL_META_RE = re.compile(r"^>>\s*([^:\n]{1,60}):\s*(.*)$")
_CL_TOKEN_RE = re.compile(
    r"(?P<kind>[@#~])(?:(?P<multi>[^@#~{}\n]{1,120}?)\{(?P<q1>[^{}\n]{0,80})\}"
    r"|\{(?P<q0>[^{}\n]{0,80})\}"
    r"|(?P<single>[^\W\d_][\w\-]*|\d[\w\-]*))"
)


def _cl_strip_block_comments(src: str) -> str:
    r"""Each "[- ... -]" becomes one space; an unterminated "[-" and what
    follows stay as they are. Linear: the regex it replaces
    (r"\[-.*?-\]", re.S) was quadratic on "[-[-[-..." (CodeQL 191)."""
    out: list[str] = []
    i = 0
    while True:
        a = src.find("[-", i)
        if a == -1:
            break
        b = src.find("-]", a + 2)
        if b == -1:
            break
        out.append(src[i:a])
        out.append(" ")
        i = b + 2
    out.append(src[i:])
    return "".join(out)


def _cl_section_title(s: str) -> str:
    r"""A "= Title =" line's title: what r"^=+\s*(.*?)\s*=*$" took as
    group(1), without the regex, which was quadratic on "=x" + a long run of
    spaces + "y" (CodeQL 194/195). ``s`` is already stripped and starts with
    "="."""
    return s.lstrip("=").rstrip("=").strip()


def _cl_amount(q: str | None) -> str:
    q = (q or "").strip()
    if not q:
        return ""
    qty, _, unit = q.partition("%")
    qty, unit = qty.strip(), unit.strip()
    return f"{qty} {unit}".strip()


def parse_cooklang(text: str, *, title: str | None = None) -> Recipe | None:
    """A :class:`Recipe` from Cooklang text, or None when it has no steps."""
    src = (text or "")[:200_000].replace("\r\n", "\n").replace("\r", "\n")
    meta: dict[str, str] = {}
    # Front matter: "---" lines around "key: value" lines.
    if src.startswith("---\n"):
        end = src.find("\n---", 4)
        if end != -1:
            for line in src[4:end].split("\n"):
                k, sep, v = line.partition(":")
                if sep and k.strip():
                    meta.setdefault(k.strip().lower(), v.strip().strip("\"'"))
            src = src[end + 4:]
    src = _cl_strip_block_comments(src)
    src = _CL_LINE_COMMENT_RE.sub("", src)

    ingredients: list[str] = []
    seen: set[str] = set()
    steps: list[dict[str, Any]] = []
    section: str | None = None
    paragraph: list[str] = []

    def token(m: re.Match[str]) -> str:
        kind = m.group("kind")
        name = (m.group("multi") or m.group("single") or "").strip()
        amount = _cl_amount(m.group("q1") if m.group("multi") is not None else m.group("q0"))
        if kind == "@":
            line = f"{amount} {name}".strip() if amount else name
            key = line.lower()
            if name and key not in seen and len(ingredients) < LIST_MAX:
                seen.add(key)
                ingredients.append(clean_text(line, INGREDIENT_MAX))
            return name
        if kind == "#":
            return name
        return amount or name           # a timer reads as its time

    def flush() -> None:
        if paragraph:
            raw = " ".join(paragraph)
            said = _CL_TOKEN_RE.sub(token, raw)
            t = clean_text(said, STEP_MAX)
            if t and len(steps) < LIST_MAX:
                steps.append({"text": t, "section": section})
            paragraph.clear()

    for line in src.split("\n"):
        s = line.strip()
        if not s:
            flush()
            continue
        mm = _CL_META_RE.match(s)
        if mm:
            meta.setdefault(mm.group(1).strip().lower(), mm.group(2).strip())
            continue
        if s.startswith("="):
            flush()
            section = clean_text(_cl_section_title(s), SECTION_MAX) or None
            continue
        paragraph.append(s)
    flush()
    if not steps:
        return None
    source = meta.get("source") or meta.get("source.url") or None
    if source and not re.match(r"^https?://", source, re.I):
        source = None
    return Recipe(
        title=clean_text(meta.get("title") or title or "", TITLE_MAX) or "Untitled recipe",
        ingredients=ingredients,
        steps=steps,
        description=clean_text(meta.get("description"), DESCRIPTION_MAX),
        servings=_servings(meta.get("servings") or meta.get("serves") or meta.get("yield")),
        prep_s=parse_duration(meta.get("prep time") or meta.get("time.prep")),
        cook_s=parse_duration(meta.get("cook time") or meta.get("time.cook")),
        total_s=parse_duration(meta.get("time") or meta.get("duration") or meta.get("total time")),
        source_url=source[:URL_MAX] if source else None,
        site_name=site_of(source) if source else None,
        author=clean_text(meta.get("author"), SHORT_MAX) or None,
    )


__all__ = [
    "Recipe", "clean_text", "jsonld_blocks", "microdata_recipes", "page_meta", "parse_cooklang",
    "parse_duration", "recipe_from_html", "recipe_from_node", "recipe_nodes", "site_of", "step_duration",
]
