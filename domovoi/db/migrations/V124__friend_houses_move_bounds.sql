-- V124 — Friend Houses: a move is finished or undone, never left for ever.
--
-- friend_houses_friends.move_started_at when the move began. A move whose
--                                       friend was NEVER told (move_acked_at
--                                       empty) is undone a set time after
--                                       it, so a friend that is never
--                                       reached cannot hold one of the move
--                                       places for ever.
-- friend_houses_friends.move_loaded_at  when a reconcile that wrote the
--                                       friend's key on the new address had
--                                       Tor load it. move_ready_at follows a
--                                       settle time later: a signal that
--                                       was delivered is not yet a key that
--                                       Tor serves.
-- friend_houses_friends.move_undone_at  when a move was undone: the same
--                                       friend is not picked again for a
--                                       while.
--
-- IF NOT EXISTS throughout. No semicolon or double dash inside a
-- statement: the test kits split this file naively.

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS move_started_at TIMESTAMPTZ;

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS move_loaded_at TIMESTAMPTZ;

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS move_undone_at TIMESTAMPTZ;

UPDATE friend_houses_friends SET move_started_at = now() WHERE moving_from IS NOT NULL AND move_started_at IS NULL;

UPDATE friend_houses_friends SET move_loaded_at = move_ready_at WHERE move_ready_at IS NOT NULL AND move_loaded_at IS NULL;
