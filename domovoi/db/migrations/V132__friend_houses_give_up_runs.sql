-- V132 — Friend Houses: how an unconfirmed friendship's tries have gone, and
-- a block's new address until it is handed over.
--
-- friend_houses_friends.give_up_kind   the current run: refused, silent or
--     orphan (domovoi/friend_houses/friending.py, note_attempt).
-- friend_houses_friends.give_up_days, give_up_day, give_up_tries   the days
--     this house was up and tried, the last of them, and the tries.
-- friend_houses_blocked.move_from   the addresses a block still has to give
--     new onions: shard -> the onion key it had (null: not seen yet).
--
-- refused_since (V130) measured time passed, not tries made: it goes.
--
-- No semicolon or double dash inside a statement: the test kits split this
-- file naively.

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS give_up_kind TEXT;

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS give_up_days INTEGER NOT NULL DEFAULT 0;

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS give_up_day DATE;

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS give_up_tries INTEGER NOT NULL DEFAULT 0;

ALTER TABLE friend_houses_friends DROP COLUMN IF EXISTS refused_since;

ALTER TABLE friend_houses_blocked ADD COLUMN IF NOT EXISTS move_from JSONB;
