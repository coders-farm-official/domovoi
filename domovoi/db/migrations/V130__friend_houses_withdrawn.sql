-- V130 — Friend Houses: requests this house gave up.
--
-- A request taken back (or expired) may still be accepted by the house that
-- was asked, which then lists this house as a friend. What is kept here lets
-- that accept arrive and be answered with a removal notice, so both houses
-- agree (domovoi/friend_houses/store.py, remember_withdrawn): at most 16
-- rows, each for 31 days, one per house.
--
-- No semicolon or double dash inside a statement: the test kits split this
-- file naively.

CREATE TABLE IF NOT EXISTS friend_houses_withdrawn (
    house_key    BYTEA PRIMARY KEY CHECK (octet_length(house_key) = 32),
    session_key  BYTEA NOT NULL CHECK (octet_length(session_key) = 32),
    reach_public BYTEA NOT NULL CHECK (octet_length(reach_public) = 32),
    reach_gift   BYTEA,
    invite_id    TEXT,
    state        TEXT NOT NULL DEFAULT 'sent' CHECK (state IN ('unsent', 'sent')),
    expired      BOOLEAN NOT NULL DEFAULT FALSE,
    code         TEXT,
    shard        SMALLINT NOT NULL DEFAULT 0 CHECK (shard >= 0),
    name         TEXT,
    until        TIMESTAMPTZ NOT NULL
);
