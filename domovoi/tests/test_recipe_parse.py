"""Reading recipes out of pages and Cooklang (1.6.0, domovoi/recipes/parse.py).

DB-free and network-free. The pages in fixtures/recipes/ are shaped like the
real thing (a blog plugin's @graph, a news site's top-level array with a
typed list and step sections, an older microdata page, a page with no
recipe), on made-up sites.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from domovoi.recipes import parse as P
from domovoi.recipes import worker

FIX = Path(__file__).with_name("fixtures") / "recipes"


def _page(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def _ld(obj) -> str:
    return f'<html><head><script type="application/ld+json">{json.dumps(obj)}</script></head></html>'


# ─── real-world-shaped pages ───────────────────────────────────────────────


def test_a_blog_graph_recipe():
    r = P.recipe_from_html(_page("blog_graph.html"), "https://sambakes.example/banana-bread/")
    assert r.title == "Easy Banana Bread"
    assert r.site_name == "Sam Bakes" and r.author == "Sam"
    assert r.source_url == "https://sambakes.example/banana-bread/"
    assert r.description == "Moist banana bread made in one bowl – no mixer needed."
    assert r.ingredients[0] == "3 ripe bananas (mashed)" and len(r.ingredients) == 8
    assert len(r.steps) == 5
    assert r.steps[0] == {"text": "Preheat the oven to 350°F (175°C) and butter a 4x8-inch loaf pan.", "section": None}
    assert (r.prep_s, r.cook_s, r.total_s) == (15 * 60, 55 * 60, 70 * 60)
    assert r.servings == "1 loaf (10 slices)"            # the one that says what it counts
    assert r.image_url == "https://sambakes.example/wp-content/uploads/banana-bread.jpg"


def test_a_news_array_with_sections_tips_and_a_trailing_comma():
    r = P.recipe_from_html(_page("news_sections.html"), "https://cooking.example/recipes/123-chili")
    assert r.title == "Weeknight Chili With Cornbread Topping"
    assert r.site_name == "Cooking Desk"
    assert r.author == "Alex Rivera, Jo Chen"
    assert r.servings == "6 servings"
    assert (r.prep_s, r.total_s, r.cook_s) == (20 * 60, 90 * 60, None)
    assert r.image_url == "https://cooking.example/images/chili-large.jpg"   # relative, made whole
    sections = [s["section"] for s in r.steps]
    assert sections == ["For the chili"] * 3 + ["For the topping"] * 2       # the tip is not a step
    assert r.steps[0]["text"] == "Heat the oil in a large pot. Add the onion and cook until soft, about 8 minutes."
    assert all("<" not in s["text"] for s in r.steps)
    assert [P.step_duration(s["text"]) for s in r.steps] == [480, None, 1200, None, 1800]


def test_a_microdata_page():
    r = P.recipe_from_html(_page("plain_microdata.html"), "https://www.peasoup.example/grandma")
    assert r.title == "Grandma's Pea Soup"
    assert r.ingredients == ["500 g dried split peas", "1 onion", "2 carrots & 1 leek"]
    assert [s["text"] for s in r.steps] == [
        "Rinse the peas.", "Put everything in a pot with 2 litres of water.", "Simmer for 1 hour, stirring now and then."]
    assert r.servings == "4 servings" and r.cook_s == 3600
    assert r.author == "Pat"
    assert r.site_name == "peasoup.example"             # no name on the page: the host
    assert r.image_url == "https://www.peasoup.example/img/pea-soup.png"


def test_a_page_with_no_recipe_is_none_never_a_guess():
    assert P.recipe_from_html(_page("no_recipe.html"), "https://tips.example/x") is None
    assert P.recipe_from_html("", None) is None
    assert P.recipe_from_html("<html><body>Just words about cake.</body></html>", None) is None


def test_the_parse_child_reads_a_page():
    out = worker.run_child(_page("blog_graph.html").encode("utf-8"), "utf-8", "https://sambakes.example/b/")
    assert out["title"] == "Easy Banana Bread" and len(out["steps"]) == 5
    assert worker.run_child(_page("no_recipe.html").encode(), "utf-8", "https://x.example/") is None
    assert worker.LAST_CHILD[0].poll() is not None


def test_a_slow_parse_is_stopped(monkeypatch):
    with pytest.raises(worker.ParseTooSlow):
        worker.run_child(b"<p>" + b"<a" * 10, "utf-8", "", timeout=0.0001)
    assert worker.LAST_CHILD[0].poll() is not None      # the child is gone


# ─── JSON-LD shapes ─────────────────────────────────────────────────────────

BASE = {"name": "Toast", "recipeIngredient": ["bread"], "recipeInstructions": "Toast it."}


@pytest.mark.parametrize("wrap", [
    lambda r: {**r, "@type": "Recipe"},
    lambda r: [{"@type": "WebSite"}, {**r, "@type": "Recipe"}],
    lambda r: {"@context": "https://schema.org", "@graph": [{"@type": "Organization"}, {**r, "@type": "Recipe"}]},
    lambda r: {"@type": "WebPage", "mainEntity": {**r, "@type": "Recipe"}},
    lambda r: {**r, "@type": ["Recipe", "NewsArticle"]},
    lambda r: {**r, "@type": "schema:Recipe"},
    lambda r: {**r, "@type": "http://schema.org/Recipe"},
])
def test_the_recipe_is_found_wherever_the_page_puts_it(wrap):
    r = P.recipe_from_html(_ld(wrap(BASE)))
    assert r is not None and r.title == "Toast" and r.steps == [{"text": "Toast it.", "section": None}]


def test_cdata_and_comment_wrappers():
    raw = '<script type="application/ld+json">//<![CDATA[\n' + json.dumps({**BASE, "@type": "Recipe"}) + '\n//]]></script>'
    assert P.recipe_from_html(raw).title == "Toast"
    raw = '<script type="application/ld+json"><!--' + json.dumps({**BASE, "@type": "Recipe"}) + '--></script>'
    assert P.recipe_from_html(raw).title == "Toast"


@pytest.mark.parametrize(("instructions", "want"), [
    ("Mix.\nBake.\n\nCool.", ["Mix.", "Bake.", "Cool."]),
    ("<ol><li>Mix.</li><li>Bake.</li></ol>", ["Mix.", "Bake."]),
    ("<p>Mix.<br>Bake.</p>", ["Mix.", "Bake."]),
    (["1. Mix.", "Step 2: Bake."], ["Mix.", "Bake."]),
    ([{"@type": "HowToStep", "name": "Mix."}, {"@type": "HowToStep", "text": ["Bake", "well."]}], ["Mix.", "Bake well."]),
    ({"@type": "ItemList", "itemListElement": [{"@type": "HowToStep", "text": "Mix."}]}, ["Mix."]),
    ([{"@type": "HowToStep", "itemListElement": [{"@type": "HowToDirection", "text": "Mix."},
                                                 {"@type": "HowToTip", "text": "Gently."}]}], ["Mix."]),
    ("Mix &amp; bake &lt;b&gt;now&lt;/b&gt;.", ["Mix & bake now."]),
])
def test_instruction_shapes(instructions, want):
    r = P.recipe_from_node({"@type": "Recipe", "name": "x", "recipeInstructions": instructions})
    assert [s["text"] for s in r.steps] == want


def test_nested_sections_keep_their_names():
    node = {"@type": "Recipe", "name": "x", "recipeIngredient": ["a"], "recipeInstructions": [
        {"@type": "HowToSection", "name": "Dough", "itemListElement": [{"@type": "HowToStep", "text": "Knead."}]},
        {"@type": "HowToStep", "text": "Rest."},
    ]}
    assert P.recipe_from_node(node).steps == [{"text": "Knead.", "section": "Dough"}, {"text": "Rest.", "section": None}]


def test_older_ingredients_key_and_a_string():
    r = P.recipe_from_node({"@type": "Recipe", "name": "x", "ingredients": "1 egg\n2 cups milk"})
    assert r.ingredients == ["1 egg", "2 cups milk"] and r.steps == []


def test_nothing_to_cook_is_none():
    assert P.recipe_from_node({"@type": "Recipe", "name": "Just a name"}) is None


def test_the_fullest_recipe_wins():
    page = _ld([{"@type": "Recipe", "name": "Related", "recipeIngredient": ["x"]},
                {**BASE, "@type": "Recipe", "name": "Main", "recipeIngredient": ["a", "b"]}])
    assert P.recipe_from_html(page).title == "Main"


@pytest.mark.parametrize(("value", "want"), [
    ("PT1H30M", 5400), ("PT90M", 5400), ("P0DT0H20M", 1200), ("PT20M0S", 1200), ("pt45m", 2700),
    ("P1DT2H", 93600), ("PT1.5H", 5400), ("PT0S", None), ("PT", None), ("P", None), ("", None),
    ("P30D", None), ("soon", None), ("1 hr 30 mins", 5400), ("45 minutes", 2700), (["PT5M"], 300), (30, None),
])
def test_iso_8601_durations(value, want):
    assert P.parse_duration(value) == want


@pytest.mark.parametrize(("value", "want"), [
    (4, "4 servings"), ("4", "4 servings"), ("Makes 12 muffins", "Makes 12 muffins"),
    (["4", "4 servings"], "4 servings"), (["8", "1 loaf"], "1 loaf"), (None, None), ([], None),
])
def test_yields(value, want):
    assert P._servings(value) == want


def test_images_and_unsafe_ones():
    assert P._image_url({"@type": "ImageObject", "contentUrl": "/a.jpg"}, "https://x.example/r") == "https://x.example/a.jpg"
    assert P._image_url([{"url": "https://cdn.example/b.webp"}], None) == "https://cdn.example/b.webp"
    assert P._image_url("javascript:alert(1)", None) is None
    assert P._image_url("data:image/png;base64,AAAA", None) is None


def test_text_is_plain():
    assert P.clean_text("<script>x</script>Hi\x00 there  <b>you</b> .") == "x Hi there you."
    assert len(P.clean_text("a" * 5000, 100)) == 100


# ─── a step's time ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(("text", "want"), [
    ("Bake for 25 minutes.", 1500), ("Simmer 10-15 mins", 600), ("simmer ten to fifteen minutes", 600),
    ("Roast 1 hour and 15 minutes", 4500), ("Cook for 2 hours 30 minutes.", 9000), ("Rest half an hour", 1800),
    ("Boil for 30 seconds", None), ("Chill overnight", None), ("Bake for 20 hours", None),
    ("Add 2 cups of flour", None), ("Cook for a minute", 60),
])
def test_step_duration(text, want):
    assert P.step_duration(text) == want


# ─── Cooklang ───────────────────────────────────────────────────────────────

COOKLANG = """---
title: Easy Pancakes
servings: 2
source: https://pancakes.example/easy
---
-- a comment that is not a step
Crack @eggs{3} into a #blender, then add @plain flour{125%g}, @milk{250%ml} and @sea salt{1%pinch}.

= Cook =
Pour into a #non-stick frying pan{} and cook for ~{3%minutes}. [- flip once -]
Serve with @maple syrup{} and @lemon.
"""


def test_cooklang():
    r = P.parse_cooklang(COOKLANG)
    assert r.title == "Easy Pancakes" and r.servings == "2 servings"
    assert r.source_url == "https://pancakes.example/easy" and r.site_name == "pancakes.example"
    assert r.ingredients == ["3 eggs", "125 g plain flour", "250 ml milk", "1 pinch sea salt", "maple syrup", "lemon"]
    assert r.steps == [
        {"text": "Crack eggs into a blender, then add plain flour, milk and sea salt.", "section": None},
        {"text": "Pour into a non-stick frying pan and cook for 3 minutes. Serve with maple syrup and lemon.",
         "section": "Cook"},
    ]
    assert P.step_duration(r.steps[1]["text"]) == 180


def test_cooklang_metadata_lines_and_nothing():
    r = P.parse_cooklang(">> title: Tea\n>> source: not a link\n\nBoil @water{500%ml}.", title="ignored")
    assert r.title == "Tea" and r.source_url is None and r.ingredients == ["500 ml water"]
    assert P.parse_cooklang("-- only a comment\n") is None
    assert P.parse_cooklang("") is None


# ─── it stays quick on a hostile page ───────────────────────────────────────


def test_the_jsonld_scan_is_linear():
    hostile = "<script " * 50_000 + '<script type="application/ld+json"' + "a" * 200_000
    t = time.perf_counter()
    P.jsonld_blocks(hostile)
    P.page_meta("<meta " * 100_000)
    P.clean_text("<" * 200_000)
    assert time.perf_counter() - t < 3.0
