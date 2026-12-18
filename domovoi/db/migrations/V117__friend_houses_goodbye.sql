-- V117 — Removing a friend tells the other house (1.6.0, owner 2026-12-08).
--
-- When this house removes a friend (not when it blocks: blocking stays
-- silent), it sends a small signed "unfriended" notice
-- (envelope.KIND_UNFRIEND) over the Friend Houses channel, then drops the
-- friend as before. The other house drops the friendship on its side and
-- shows "<house> removed you as a friend"; what already arrived stays.
--
-- friend_houses_goodbyes: a notice still on its way, kept after the friend
-- row is gone so it can be tried again (the retry pass), for at most seven
-- days; delivered or expired, the row goes. It keeps only what reaching
-- that one house takes: its keys (house, session, onion) and the client
-- key to reach its onion, the hybrid pins to call it the way it accepts,
-- and the signed envelope. No message content, nothing else.
--
-- IF NOT EXISTS throughout. No semicolon or double dash inside a
-- statement: the test kits split this file naively.

CREATE TABLE IF NOT EXISTS friend_houses_goodbyes (
    house_key      BYTEA PRIMARY KEY CHECK (octet_length(house_key) = 32),
    friend_name    TEXT NOT NULL CHECK (length(friend_name) BETWEEN 1 AND 60),
    session_key    BYTEA NOT NULL CHECK (octet_length(session_key) = 32),
    onion_key      BYTEA NOT NULL CHECK (octet_length(onion_key) = 32),
    reach_private  BYTEA CHECK (reach_private IS NULL OR octet_length(reach_private) = 32),
    pq_pinned      BOOLEAN NOT NULL DEFAULT FALSE,
    pq_commit      BYTEA,
    v2_seen        BOOLEAN NOT NULL DEFAULT FALSE,
    msg_id         BYTEA NOT NULL CHECK (octet_length(msg_id) = 16),
    envelope       BYTEA NOT NULL,
    attempts       INT NOT NULL DEFAULT 0,
    last_error     TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at     TIMESTAMPTZ NOT NULL DEFAULT (now() + interval '7 days')
);
