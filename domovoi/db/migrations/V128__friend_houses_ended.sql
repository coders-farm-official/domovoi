-- V128 — Friend Houses: ended friendships in their own table.
--
-- The tags of friendships that ended (domovoi/friend_houses/goodbye.py,
-- note_ended) were kept in the household_settings row 'friend_houses', which
-- holds at most 32 KB: after a few hundred removed houses no friend could be
-- removed. Here each tag is a row, and rows older than 30 days are deleted
-- as new ones are written (a removal notice lives 7 days).
--
-- The entries already stored carry no date: they start their 30 days now.
--
-- This runs before V129, which adds a key to the same row: a row near the
-- 32 KB cap has no room for it until the history has left, and a failed
-- migration would block every later update.
--
-- A small old history (up to 8 KB of row) also stays in the row, unread by
-- this release. An update rolled back without its database restore runs
-- 1.6.1 again, which looks only there to ignore a late removal notice from
-- an earlier friendship.
--
-- No semicolon or double dash inside a statement: the test kits split this
-- file naively.

CREATE TABLE IF NOT EXISTS friend_houses_ended (
    house_key BYTEA NOT NULL,
    tag       BYTEA NOT NULL,
    ended_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (house_key, tag)
);

INSERT INTO friend_houses_ended (house_key, tag)
SELECT decode(h.key, 'hex'), decode(t.value, 'hex')
    FROM household_settings hs
    CROSS JOIN LATERAL jsonb_each(
        CASE WHEN jsonb_typeof(hs.value -> 'fh_ended_friendships') = 'object'
             THEN hs.value -> 'fh_ended_friendships' ELSE jsonb_build_object() END) AS h
    CROSS JOIN LATERAL jsonb_array_elements_text(
        CASE WHEN jsonb_typeof(h.value) = 'array' THEN h.value ELSE jsonb_build_array() END) AS t(value)
    WHERE hs.key = 'friend_houses' AND h.key ~ '^([0-9a-f][0-9a-f])+$' AND t.value ~ '^([0-9a-f][0-9a-f])+$'
ON CONFLICT DO NOTHING;

UPDATE household_settings SET value = value - 'fh_ended_friendships'
    WHERE key = 'friend_houses' AND octet_length(value::text) > 8192;
