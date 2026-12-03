-- V102 — kids' room listen-in (1.6.0, plan item 2).
--
-- An admin marks a room as a kids' room and picks its parents. A parent,
-- or any admin, may then listen in from the phone app: the room's sound to
-- the phone, with talk-back, for 30 minutes at a time (renewable), with a
-- chime by default and the satellite's light on. Nothing is recorded. The
-- rules live in domovoi/kids_room.py; docs/SECURITY_PRIVACY.md, "Kids'
-- room listen-in", says them in plain words.
--
-- kids_rooms: one row per kids' room. chime: whether the room hears the
-- connected and disconnected chimes (true unless an admin turned it off).
--
-- kids_room_parents: who may listen besides admins. devices_confirmed_at:
-- a parent's phone counts only if its claim ("This is me") was set by an
-- admin, approved through a claim request, or made at or before this
-- moment (the admin picking the parent, or pressing "Allow <name>'s
-- devices"). A later self-claim by some other phone does not.
--
-- people.is_child: an admin's marker. Children can't be parents and can't
-- read the listen log. False for everyone until an admin says otherwise.
--
-- kids_listen_log: who listened (or tried), which room, from when to when.
-- No foreign keys: the log outlives the people, devices and rooms it
-- names, so names are copied in. kind:
--   'listen'   a session. ended_at null while it runs. end_reason:
--              'ended' (the listener), 'time_limit', 'not_allowed' (the
--              30-second recheck refused it), 'room_ended' (the room hung
--              up or went offline), 'did_not_start', 'failed'.
--   'refused'  a keyed device asked and was refused (end_reason says why).
--   'cleared'  an admin cleared the log; cleared_count entries went.
-- Two rules below keep the log honest at the database: a 'cleared' row
-- can't be deleted, and a finished row (or any non-listen row) can't be
-- changed. Clearing deletes finished 'listen' and 'refused' rows only.
--
-- IF NOT EXISTS throughout. No semicolon or double dash inside a
-- statement: the test kits split this file naively.

CREATE TABLE IF NOT EXISTS kids_rooms (
    room_id     TEXT        PRIMARY KEY REFERENCES rooms(room_id) ON DELETE CASCADE,
    chime       BOOLEAN     NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS kids_room_parents (
    room_id              TEXT        NOT NULL REFERENCES kids_rooms(room_id) ON DELETE CASCADE,
    person_id            BIGINT      NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    added_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    devices_confirmed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (room_id, person_id)
);

CREATE INDEX IF NOT EXISTS idx_kids_room_parents_person ON kids_room_parents (person_id);

ALTER TABLE people ADD COLUMN IF NOT EXISTS is_child BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS kids_listen_log (
    id            BIGSERIAL   PRIMARY KEY,
    kind          TEXT        NOT NULL DEFAULT 'listen'
                  CHECK (kind IN ('listen', 'refused', 'cleared')),
    room_id       TEXT,
    room_name     TEXT,
    person_id     BIGINT,
    person_name   TEXT,
    device_id     TEXT,
    device_name   TEXT,
    as_admin      BOOLEAN     NOT NULL DEFAULT FALSE,
    chime         BOOLEAN,
    started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at    TIMESTAMPTZ,
    ended_at      TIMESTAMPTZ,
    end_reason    TEXT,
    renewals      INTEGER     NOT NULL DEFAULT 0,
    cleared_count INTEGER,
    CONSTRAINT kids_listen_log_names_chk CHECK (
        char_length(coalesce(room_name, '')) <= 200
        AND char_length(coalesce(person_name, '')) <= 200
        AND char_length(coalesce(device_name, '')) <= 200
        AND char_length(coalesce(end_reason, '')) <= 40
    )
);

CREATE INDEX IF NOT EXISTS idx_kids_listen_log_started ON kids_listen_log (started_at DESC, id DESC);

CREATE OR REPLACE RULE kids_listen_log_keep_cleared AS
    ON DELETE TO kids_listen_log WHERE OLD.kind = 'cleared' DO INSTEAD NOTHING;

CREATE OR REPLACE RULE kids_listen_log_finished_fixed AS
    ON UPDATE TO kids_listen_log WHERE OLD.kind <> 'listen' OR OLD.ended_at IS NOT NULL DO INSTEAD NOTHING;
