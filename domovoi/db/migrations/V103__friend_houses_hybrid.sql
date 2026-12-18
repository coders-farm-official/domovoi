-- V103 — hybrid (X25519 + ML-KEM-768) Friend Houses connections (1.6.0,
-- design note PQ-HYBRID; docs/FRIEND_HOUSES_WIRE.md, "Hybrid handshakes").
--
-- friend_houses_friends, per friend:
--   pq_since           when this house learned the friend speaks DFH2 (a
--                      DFH2 handshake with it completed, it showed a v2
--                      statement saying so, or its CAPS said 4 inside a
--                      DFH1 call). From then on it is called with DFH2
--                      only and a DFH1 call from it is refused.
--   pq_commit          the SHA-256 of the friend's ML-DSA-65 key, from the
--                      first v2 statement seen. Sticky: a v2 statement
--                      with another value is refused. Only a new friending
--                      (a new row) changes it; the admin allowance never.
--   statement_version  the highest statement version seen (1 or 2). Only
--                      goes up: a v1 statement is never taken as the
--                      address of a friend that showed a v2 one.
--   pq_problem         null, 'went_back' (pinned, then called with DFH1:
--                      it went back to an older Domovoi) or 'key_changed'
--                      (a v2 statement with another commitment).
--   dfh1_at            when a DFH2 call last fell back to DFH1 (closed
--                      before message 2): the next calls go straight to
--                      DFH1 for a day, still behind the CAPS check.
--   classical_from, classical_until, classical_by
--                      an admin's "Allow without the extra protection" for
--                      this one friend: at most 7 days, ended early by its
--                      next DFH2 handshake. Logged in friend_houses_pq_log.
--
-- friend_houses_invites.version: the friend file version an invite hands
-- out (2: pairing v2, DFP2; 3: pairing v3, DFP3, the hybrid one). Rows
-- made before this migration are v2.
--
-- friend_houses_state.own_pq_commit: this house's own ML-DSA commitment
-- as last sent, so a key file restored without (or with another) ML-DSA
-- key is noticed instead of quietly replaced.
--
-- friend_houses_pq_log: who allowed a friend without the extra protection,
-- when, and when (and why) it ended. Never pruned with the friend: the
-- friend's house key is kept, not its row id.

ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS pq_since TIMESTAMPTZ;
ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS pq_commit BYTEA
    CHECK (pq_commit IS NULL OR octet_length(pq_commit) = 32);
ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS statement_version SMALLINT NOT NULL DEFAULT 1
    CHECK (statement_version IN (1, 2));
ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS pq_problem TEXT
    CHECK (pq_problem IS NULL OR pq_problem IN ('went_back', 'key_changed'));
ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS dfh1_at TIMESTAMPTZ;
ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS classical_from TIMESTAMPTZ;
ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS classical_until TIMESTAMPTZ;
ALTER TABLE friend_houses_friends ADD COLUMN IF NOT EXISTS classical_by TEXT;

ALTER TABLE friend_houses_invites ADD COLUMN IF NOT EXISTS version SMALLINT NOT NULL DEFAULT 2
    CHECK (version IN (2, 3));

ALTER TABLE friend_houses_state ADD COLUMN IF NOT EXISTS own_pq_commit BYTEA
    CHECK (own_pq_commit IS NULL OR octet_length(own_pq_commit) = 32);

CREATE TABLE IF NOT EXISTS friend_houses_pq_log (
    id          BIGSERIAL PRIMARY KEY,
    house_key   BYTEA NOT NULL,
    event       TEXT NOT NULL CHECK (event IN ('allowed', 'ended_expired', 'ended_updated',
                                                'ended_admin', 'ended_removed')),
    by_whom     TEXT,
    until_at    TIMESTAMPTZ,
    at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS friend_houses_pq_log_house ON friend_houses_pq_log (house_key, at);
