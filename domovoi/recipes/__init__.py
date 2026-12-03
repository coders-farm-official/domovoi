"""Recipes and cooking mode (1.6.0, plan item 6).

* :mod:`domovoi.recipes.parse` — a recipe out of a web page (schema.org
  ``Recipe`` as JSON-LD, or microdata) or Cooklang text. Pure, standard
  library only: it also runs in the parse child (:mod:`.worker`).
* :mod:`domovoi.recipes.fetch` — "add a recipe from a link": the page is
  fetched through the house's outbound-fetch gate (``domovoi/net_safety.py``,
  ``domovoi/egress.py``) only when someone asks, and parsed in a child
  process that is killed if it runs over.
* :mod:`domovoi.recipes.store` — the ``recipes`` table (V109), shared by
  the web's Recipes page and voice.
* :mod:`domovoi.recipes.cooking` — the cooking sessions ("let's cook …",
  "next", "repeat"): one per room, or per chat for typed turns, in memory.
* :mod:`domovoi.recipes.routes` — the core's ``/v1/recipes`` routes.

Nothing here asks a model for a recipe: a page with no recipe on it is
answered "I couldn't find a recipe on that page."

Kept import-light (no app, no settings): the parse child imports
:mod:`domovoi.recipes.parse` through this package.
"""
