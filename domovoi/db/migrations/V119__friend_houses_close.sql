-- V119 — Friend Houses: close friends (1.6.0).
--
-- A house keeps an eye on up to 8 close friends (CLOSE_MAX in
-- domovoi/friend_houses/limits.py): only they are checked for "online" and
-- told "I'm back" at start-up. Every other friend is connected to only when
-- something is sent to them. Every feature works with every friend.
--
-- friend_houses_friends.close   the friend is one of the house's close friends.
-- friend_houses_state.close_note   a one-time note for the admin: this house had
--                                  more than 8 friends when this was added, so
--                                  the 8 heard from most recently were made close.
--
-- The backfill picks the 8 active friends heard from most recently (never
-- heard from last, ties by the newest message to or from them, then the
-- newest friend). It runs only while no friend is close yet, so running
-- this file again never undoes a choice. IF NOT EXISTS throughout. No
-- semicolon or double dash inside a statement: the test kits split this
-- file naively.

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS close BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE friend_houses_state ADD COLUMN IF NOT EXISTS close_note BOOLEAN NOT NULL DEFAULT FALSE;

UPDATE friend_houses_state SET close_note = TRUE
    WHERE id = 1
      AND (SELECT count(*) FROM friend_houses_friends WHERE state = 'active') > 8
      AND NOT EXISTS (SELECT 1 FROM friend_houses_friends WHERE close);

UPDATE friend_houses_friends SET close = TRUE
    WHERE NOT EXISTS (SELECT 1 FROM friend_houses_friends WHERE close)
      AND id IN (
        SELECT f.id FROM friend_houses_friends f
        WHERE f.state = 'active'
        ORDER BY f.last_seen_at DESC NULLS LAST,
                 (SELECT max(m.created_at) FROM friend_houses_messages m WHERE m.house_key = f.house_key) DESC NULLS LAST,
                 f.added_at DESC, f.id
        LIMIT 8);
