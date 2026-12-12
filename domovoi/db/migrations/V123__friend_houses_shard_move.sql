-- V123 — Friend Houses: moving a friend to another hidden address (1.6.0).
--
-- A house that reached 1.6.0 with more than one address's worth of friends
-- keeps them all on shard 0, and a Tor reload on an address with many
-- authorized clients can cut a connected friend off for minutes. So the
-- overflow is moved: a friend gets another address's statement (an ordinary
-- address change) and holds its key on BOTH addresses until it has used the
-- new one.
--
-- friend_houses_friends.moving_from   the address the friend is leaving
--                                     (NULL: not moving). While it is set,
--                                     the friend's key is on that address
--                                     and on the one in shard.
-- friend_houses_friends.move_acked_at when this house first delivered the
--                                     new address's statement to the friend
--                                     (NULL until it did). The move is
--                                     dropped a set time after it, whether
--                                     or not the friend called in on the new
--                                     address, so no friend stays on two
--                                     addresses forever. Never set without
--                                     moving_from.
--
-- friend_houses_friends.move_ready_at when Tor had loaded the friend's key on
--                                     the new address (a reload or restart
--                                     that included it has completed). Until
--                                     then every call to the friend keeps
--                                     carrying the OLD address's statement:
--                                     a friend that stored the new one could
--                                     not reach this house at all.
--
-- IF NOT EXISTS throughout. No semicolon or double dash inside a
-- statement: the test kits split this file naively.

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS moving_from SMALLINT CHECK (moving_from >= 0);

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS move_acked_at TIMESTAMPTZ;

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS move_ready_at TIMESTAMPTZ;
