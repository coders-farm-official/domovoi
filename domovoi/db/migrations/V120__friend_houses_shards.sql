-- V120 — Friend Houses: several hidden addresses ("shards", 1.6.0).
--
-- A house's friends-only address (an onion) holds every friend's key in its
-- descriptor, and Tor caps the descriptor's size. So a house with many
-- friends spreads them over several onions, each its own "shard"
-- (FRIEND-SHARDS design note). Shard 0 is the house's existing address, so
-- no existing friend moves: every existing row gets 0.
--
-- friend_houses_friends.shard   which of this house's addresses the friend
--                               uses to reach this house (and holds its key).
-- friend_houses_invites.shard   the address a friend file reserves, so the
--                               friend made from it lands on that address.
-- friend_houses_requests.shard  the address a request this house sent
--                               authorizes its key on (so the friend made
--                               from it stays there), and for a request that
--                               arrived, the address its friend file reserved.
-- friend_houses_goodbyes.shard  the address the removed friend was on, so
--                               the notice goes out under the right statement.
--
-- IF NOT EXISTS throughout. No semicolon or double dash inside a
-- statement: the test kits split this file naively.

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS shard SMALLINT NOT NULL DEFAULT 0 CHECK (shard >= 0);

ALTER TABLE friend_houses_invites ADD COLUMN IF NOT EXISTS shard SMALLINT NOT NULL DEFAULT 0 CHECK (shard >= 0);

ALTER TABLE friend_houses_requests ADD COLUMN IF NOT EXISTS shard SMALLINT NOT NULL DEFAULT 0 CHECK (shard >= 0);

ALTER TABLE friend_houses_goodbyes ADD COLUMN IF NOT EXISTS shard SMALLINT NOT NULL DEFAULT 0 CHECK (shard >= 0);
