-- V094 — library_search_credits names the function it calls with its
-- schema (1.5.1).
--
-- pg_restore runs with an empty search_path. The generated column
-- library_tracks.search_text (V058) calls library_search_credits, which
-- called library_search_norm without a schema, so restoring a dump of the
-- database stopped at CREATE TABLE library_tracks ("function
-- library_search_norm(text) does not exist"): no pg_dump of a house made
-- since V058 could be restored, and that includes the update's own backup,
-- which scripts/linux/apply-update.sh restores when an update has to roll
-- back. The body is the same with the schema named, so the stored values
-- don't change. library_search_norm itself calls only built-in functions.
--
-- domovoi/tests/test_db_dump_restores.py dumps and restores the fully
-- migrated test database, and checks that every function a migration
-- defines names the other migration functions it calls with their schema.

CREATE OR REPLACE FUNCTION library_search_credits(t text[]) RETURNS text
    LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$
    SELECT coalesce(string_agg(public.library_search_norm(x), ' '), '') FROM unnest(t) AS x
$$;
