-- V132 — Friend Houses: how an unconfirmed friendship's tries have gone, and
-- a block's new address until it is handed over.
--
-- friend_houses_friends.give_up_runs   per kind of failure (refused, silent,
--     orphan): [days this house was up and tried, tries, the last such day].
--     Each kind counts on its own (domovoi/friend_houses/friending.py,
--     note_attempt).
-- friend_houses_blocked.move_from   the addresses a block still has to give
--     new onions: shard -> the onion key it had (null: not seen yet).
--
-- refused_since (V130) measured time passed, not tries made: it goes.
--
-- No semicolon or double dash inside a statement: the test kits split this
-- file naively.

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS give_up_runs JSONB;

ALTER TABLE friend_houses_friends DROP COLUMN IF EXISTS refused_since;

ALTER TABLE friend_houses_blocked ADD COLUMN IF NOT EXISTS move_from JSONB;
