-- Why a satellite's links have been failing, kept across a restart
-- (domovoi/link_history.py): each time its voice socket closed, and each
-- `error` frame the house sent it. Codes, times and three facts about the
-- connection; never audio, words, a message text or an address.
--
-- Bounded by the writer: per satellite the last 20 closes and the last 20
-- errors, nothing older than 30 days. A refusal before `ready` (anyone on
-- the network can cause one) is one row per reason, counted in `repeats`,
-- and never pushes out what a connected satellite was told.
CREATE TABLE satellite_link_events (
    id             BIGSERIAL PRIMARY KEY,
    satellite_id   TEXT NOT NULL
                   REFERENCES satellites (satellite_id) ON DELETE CASCADE ON UPDATE CASCADE,
    kind           TEXT NOT NULL CHECK (kind IN ('close', 'error')),
    at             TIMESTAMPTZ NOT NULL,
    reason         TEXT NOT NULL,
    close_code     INTEGER,
    after_ready    BOOLEAN NOT NULL,
    connected_sec  INTEGER,
    version        TEXT,
    address_family TEXT CHECK (address_family IN ('ipv4', 'ipv6')),
    repeats        INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX idx_satellite_link_events_satellite
    ON satellite_link_events (satellite_id, kind, at DESC);
CREATE INDEX idx_satellite_link_events_at ON satellite_link_events (at);
