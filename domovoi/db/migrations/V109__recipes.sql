-- V109 — the household's recipes (1.6.0, plan item 6: cooking mode).
--
-- recipes: one row per saved recipe, kept by Tools → Recipes (the web
-- reads and writes it through domovoi/recipes/store.py) and read by voice
-- ("let's cook banana bread", domovoi/handlers/cooking.py). Household data,
-- like the lists (V048): anyone with the household token may add, change
-- or delete one.
--
-- * ingredients: a JSON array of strings, one line each, as the recipe
--   wrote them ("2 cups flour").
-- * steps: a JSON array of {"text": ..., "section": ... or null}, in order;
--   a section is the heading a step sits under ("For the sauce").
-- * servings: as the recipe says it ("4 servings", "1 loaf"), not a number.
-- * prep_s / cook_s / total_s: seconds, or NULL when the recipe doesn't say.
-- * source_url / site_name: where it came from, always kept so the recipe
--   names its source; both NULL for one typed in by hand.
-- * image / image_type: the recipe's picture, fetched once when it was
--   imported (at most 1 MB, JPEG, PNG, WebP or GIF only), or NULL.
-- * name_key: the title folded to lower-case letters and digits, for
--   "let's cook <name>" (not unique: two "Pancakes" may be kept).
--
-- IF NOT EXISTS, so a lane patched by hand takes it again cleanly. No
-- semicolon or double dash inside a statement: the test kits split this
-- file naively.

CREATE TABLE IF NOT EXISTS recipes (
    id           BIGSERIAL PRIMARY KEY,
    title        TEXT NOT NULL,
    name_key     TEXT NOT NULL DEFAULT '',
    description  TEXT NOT NULL DEFAULT '',
    ingredients  JSONB NOT NULL DEFAULT '[]'::jsonb,
    steps        JSONB NOT NULL DEFAULT '[]'::jsonb,
    servings     TEXT,
    prep_s       INTEGER,
    cook_s       INTEGER,
    total_s      INTEGER,
    source_url   TEXT,
    site_name    TEXT,
    author       TEXT,
    notes        TEXT NOT NULL DEFAULT '',
    image        BYTEA,
    image_type   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS recipes_name_key_idx ON recipes (name_key);
CREATE INDEX IF NOT EXISTS recipes_source_url_idx ON recipes (source_url);
