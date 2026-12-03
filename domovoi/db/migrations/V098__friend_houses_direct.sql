-- V098 — Faster direct connections between friend houses (1.6.0, P1).
--
-- Fast transfer: photos and files go straight between two friend houses
-- over UDP (design note 1.6.0/TRANSPORT.md); Tor carries only the
-- coordination. domovoi/friend_houses/direct.py is the only writer. The
-- house-wide settings (on/off, the data-use accept, the port, the steps,
-- the STUN list, "Don't ask outside servers", the limits) are one
-- household_settings row, key 'friend_houses_direct'.
--
-- NO INTERNET ADDRESS IS EVER STORED HERE: not this house's, not a
-- friend's. Addresses exist only during an attempt (in memory) and live on
-- the Test screen.
--
-- friend_houses_direct_friends, one row per friend, cascading from the
-- friend row (removing or blocking a friend deletes it):
--   enabled              fast transfer on for this friend (an admin)
--   consent_at, _by      this house agreed that this friend's house may see
--                        its internet address (both houses must agree
--                        before any address is sent)
--   peer_status, _at     what the friend's last STATUS frame said (flags,
--                        router, NAT label, helper version: no addresses)
--   last_outcome, last_step, last_reason, last_at
--                        the last connection result, for the page
--
-- friend_houses_direct_attempts: one row per attempt (the log of section
-- 12): friend, purpose, which step worked or the failure reason code,
-- duration, bytes, NAT labels. Kept 90 days. friend_id is kept as text
-- (no foreign key) so the history outlives an unfriending, as messages do.
--
-- friend_houses_direct_usage: bytes per day, per friend and direction, for
-- the daily limits (20 GB per friend and 50 GB for the house by default).
--
-- IF NOT EXISTS throughout. No semicolon or double dash inside a
-- statement: the test kits split this file naively.

CREATE TABLE IF NOT EXISTS friend_houses_direct_friends (
    friend_id       TEXT PRIMARY KEY REFERENCES friend_houses_friends (id) ON DELETE CASCADE,
    enabled         BOOLEAN NOT NULL DEFAULT FALSE,
    enabled_by      TEXT,
    consent_at      TIMESTAMPTZ,
    consent_by      TEXT,
    peer_status     JSONB,
    peer_status_at  TIMESTAMPTZ,
    last_outcome    TEXT CHECK (last_outcome IS NULL OR last_outcome IN ('connected', 'failed', 'refused', 'cancelled')),
    last_step       TEXT CHECK (last_step IS NULL OR last_step IN ('dial', 'dial_back', 'punch')),
    last_reason     TEXT CHECK (last_reason IS NULL OR last_reason ~ '^[a-z_]{1,32}$'),
    last_kind       TEXT CHECK (last_kind IS NULL OR last_kind ~ '^[a-z_]{1,16}$'),
    last_at         TIMESTAMPTZ,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS friend_houses_direct_attempts (
    id           BIGSERIAL PRIMARY KEY,
    attempt_id   BYTEA NOT NULL CHECK (octet_length(attempt_id) = 16),
    friend_id    TEXT NOT NULL,
    friend_name  TEXT NOT NULL CHECK (length(friend_name) BETWEEN 1 AND 60),
    initiator    BOOLEAN NOT NULL,
    purpose      TEXT NOT NULL CHECK (purpose IN ('test', 'photos', 'files', 'call')),
    started_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at     TIMESTAMPTZ,
    outcome      TEXT CHECK (outcome IS NULL OR outcome IN ('connected', 'failed', 'refused', 'cancelled')),
    step         TEXT CHECK (step IS NULL OR step IN ('dial', 'dial_back', 'punch')),
    reason       TEXT CHECK (reason IS NULL OR reason ~ '^[a-z_]{1,32}$'),
    remote_kind  TEXT CHECK (remote_kind IS NULL OR remote_kind ~ '^[a-z_]{1,16}$'),
    bytes_in     BIGINT NOT NULL DEFAULT 0 CHECK (bytes_in >= 0),
    bytes_out    BIGINT NOT NULL DEFAULT 0 CHECK (bytes_out >= 0),
    nat_labels   TEXT[] NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS friend_houses_direct_attempts_started_idx
    ON friend_houses_direct_attempts (started_at);
CREATE INDEX IF NOT EXISTS friend_houses_direct_attempts_friend_idx
    ON friend_houses_direct_attempts (friend_id, started_at);

CREATE TABLE IF NOT EXISTS friend_houses_direct_usage (
    day        DATE NOT NULL,
    friend_id  TEXT NOT NULL,
    direction  TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    bytes      BIGINT NOT NULL DEFAULT 0 CHECK (bytes >= 0),
    PRIMARY KEY (day, friend_id, direction)
);
