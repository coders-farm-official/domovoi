-- V130 — Friend Houses: a friendship the other house hasn't confirmed.
--
-- friend_houses_friends.unconfirmed_since   set when this house accepts a
--     request, cleared when the accept arrives there. While set, and the
--     friend has never been heard from, this house may give the friendship
--     up (domovoi/friend_houses/friending.py, give_up): they took the request
--     back, it expired, or their house is gone.
--
-- Friends whose accept is still waiting to be delivered start the clock now.
--
-- No semicolon or double dash inside a statement: the test kits split this
-- file naively.

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS unconfirmed_since TIMESTAMPTZ;

UPDATE friend_houses_friends f SET unconfirmed_since = now()
    WHERE f.last_seen_at IS NULL AND f.unconfirmed_since IS NULL
      AND EXISTS (SELECT 1 FROM friend_houses_requests r
                  WHERE r.direction = 'in' AND r.state = 'accepted' AND r.house_key = f.house_key);
