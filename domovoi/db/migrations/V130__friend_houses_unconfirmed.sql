-- V130 — Friend Houses: a friendship the other house hasn't confirmed.
--
-- friend_houses_friends.unconfirmed_since   set when this house accepts a
--     request, cleared when the accept arrives there. While set, and the
--     friend has never been heard from, this house may give the friendship
--     up (domovoi/friend_houses/friending.py, give_up): they took the request
--     back, it expired, or their house is gone.
-- friend_houses_friends.refused_since   the first of an unbroken run of
--     refusals of that accept.
-- friend_houses_blocked.keep_messages, new_address   what the admin chose, for
--     a block whose cleanup is still to do.
--
-- Friends whose accept is still waiting to be delivered start the clock now.
--
-- No semicolon or double dash inside a statement: the test kits split this
-- file naively.

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS unconfirmed_since TIMESTAMPTZ;

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS refused_since TIMESTAMPTZ;

ALTER TABLE friend_houses_blocked ADD COLUMN IF NOT EXISTS keep_messages BOOLEAN NOT NULL DEFAULT TRUE;

ALTER TABLE friend_houses_blocked ADD COLUMN IF NOT EXISTS new_address BOOLEAN NOT NULL DEFAULT TRUE;

UPDATE friend_houses_friends f SET unconfirmed_since = now()
    WHERE f.last_seen_at IS NULL AND f.unconfirmed_since IS NULL
      AND EXISTS (SELECT 1 FROM friend_houses_requests r
                  WHERE r.direction = 'in' AND r.state = 'accepted' AND r.house_key = f.house_key);
