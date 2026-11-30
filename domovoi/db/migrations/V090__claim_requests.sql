-- V090 — Claim approval (1.5.0, design-notes CLAIM-APPROVAL.md).
--
-- When a person is already linked to one phone or browser, a second
-- device's "This is me" asks the devices already linked to that person to
-- approve it (web/backend/api/claim_requests.py). The admin route stays.
--
-- The same requests confirm a FIRST device key (review round 7,
-- R7-CHAT-1): a keyless row that already has a person, or owns chats, is
-- given its first key only after one of that person's keyed devices, or
-- an admin, says yes; and a device that lost its key gets a new one the
-- same way, keeping its id (and so its chats).
--
-- claim_requests, one row per ask:
--
--   id                     "cr_" and 24 hex characters.
--   kind                   'claim' (be this person too), 'device_key'
--                          (confirm this phone's first device key, or a
--                          new one for a lost key) or 'new_person' ("Who's
--                          using this?" → "Someone new": add a person by
--                          this name and make the device theirs).
--   proposed_name          a 'new_person' ask: the name typed.
--   person_id              the person; null for a 'device_key' ask on a
--                          row with no person (it owns chats), and for a
--                          'new_person' ask until an admin's yes creates
--                          the person: admins alone answer those.
--   asker_device_id        the asking device.
--   asker_name, asker_kind snapshotted from devices.name and platform at
--                          the ask, for the approval card.
--   match_code             four digits shown on the asking device and on
--                          the approval card, so the approver can check
--                          the card is the device in their hand.
--   key_hash               a 'device_key' ask: the SHA-256 of the key the
--                          asker was handed at the ask (it proves the asker
--                          on its reads); written to devices.device_key_hash
--                          when the ask is approved.
--   prior_key_hash         a 'device_key' ask from a device that lost its
--                          key (the row has one it can't present): the
--                          hash it replaces, so a yes replaces exactly that
--                          one. Null for a first key.
--   created_at, expires_at a request lives 5 minutes.
--   status                 pending, approved, denied, expired, cancelled,
--                          collected (an approved claim the asker read, or
--                          a device key put in place), closed (a key
--                          replacement after 5 wrong typed codes).
--   wrong_codes            wrong codes typed for a key replacement.
--   closed_reason          why it closed ('too_many_wrong_codes').
--   answered_by_device_id  the approving device (null for an admin), with
--   answered_by_name       its name at the answer (kept after a removal);
--   answered_by_admin, answered_at.
--   collected_at           when the claim was applied (the same now() as
--                          devices.owner_claimed_at, which is how People
--                          shows "linked by approval from <device>").
--
-- Approvals stay as history. Unanswered and refused asks are pruned after
-- 30 days by the web's hourly sweep.

CREATE TABLE IF NOT EXISTS claim_requests (
    id                     TEXT PRIMARY KEY,
    kind                   TEXT NOT NULL DEFAULT 'claim'
                           CHECK (kind IN ('claim', 'device_key', 'new_person')),
    proposed_name          TEXT,
    person_id              INT REFERENCES people(id) ON DELETE CASCADE,
    asker_device_id        TEXT NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
    asker_name             TEXT NOT NULL,
    asker_kind             TEXT NOT NULL,
    match_code             TEXT NOT NULL,
    key_hash               TEXT,
    prior_key_hash         TEXT,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at             TIMESTAMPTZ NOT NULL,
    status                 TEXT NOT NULL DEFAULT 'pending'
                           CHECK (status IN ('pending', 'approved', 'denied', 'expired',
                                             'cancelled', 'collected', 'closed')),
    wrong_codes            INT NOT NULL DEFAULT 0,
    closed_reason          TEXT,
    answered_by_device_id  TEXT,
    answered_by_name       TEXT,
    answered_by_admin      BOOLEAN NOT NULL DEFAULT false,
    answered_at            TIMESTAMPTZ,
    collected_at           TIMESTAMPTZ,
    CHECK (kind <> 'claim' OR person_id IS NOT NULL),
    CHECK (kind <> 'device_key' OR key_hash IS NOT NULL),
    CHECK (kind <> 'new_person' OR proposed_name IS NOT NULL)
);

-- At most one waiting ask per (person, asking device, kind).
CREATE UNIQUE INDEX IF NOT EXISTS uq_claim_requests_pending
    ON claim_requests (asker_device_id, kind, COALESCE(person_id, 0))
    WHERE status = 'pending';
-- The rate limit (asks per device in the last 10 minutes).
CREATE INDEX IF NOT EXISTS idx_claim_requests_asker
    ON claim_requests (asker_device_id, created_at);
-- An approver's list: a person's waiting asks.
CREATE INDEX IF NOT EXISTS idx_claim_requests_person
    ON claim_requests (person_id, status);

-- When a registration last presented the device's own key: a key used in
-- the last 24 hours belongs to a device that is alive, so replacing it
-- (a "lost key" ask under its id) is an admin's to approve, never a
-- household device's.
ALTER TABLE devices ADD COLUMN IF NOT EXISTS device_key_used_at TIMESTAMPTZ;
-- Every key that exists now counts as in use from the update (round 7
-- final R7F-CLAIMS-2): left NULL, every device not yet opened since would
-- read as idle. The web treats a NULL as in use, too.
UPDATE devices SET device_key_used_at = now()
 WHERE device_key_hash IS NOT NULL AND device_key_used_at IS NULL;

-- Admin sessions are bound to the phone or browser they were signed in on
-- (owner decision 2026-11-30): a change of whose that device is revokes
-- every admin session bound to it, server-side, so a closed tab's cookie
-- is dead on its next request. A session minted from a phone's day grant
-- is that phone's. A sign-in that names no device (a script) stays
-- unbound; only a password change ends it.
ALTER TABLE admin_sessions ADD COLUMN IF NOT EXISTS device_id TEXT;
CREATE INDEX IF NOT EXISTS idx_admin_sessions_device ON admin_sessions (device_id)
    WHERE device_id IS NOT NULL;
UPDATE admin_sessions s SET device_id = g.device_id
  FROM admin_phone_grants g
 WHERE s.phone_grant_id = g.id AND s.device_id IS NULL;
-- Sessions from before this version know no device: they end once, here.
-- Every admin signs in again after the update.
DELETE FROM admin_sessions WHERE device_id IS NULL;

-- A "No" blocks that (person, device) pair for an hour, unless an admin
-- clears it.
CREATE TABLE IF NOT EXISTS claim_blocks (
    person_id   INT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    device_id   TEXT NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
    until       TIMESTAMPTZ NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (person_id, device_id)
);

-- "This phone has earlier chats under an old id. Move them to it": an
-- admin's move of one device id's chats (and the other rows that follow a
-- device) to another, in one transaction. Nothing moves on its own; each
-- move is written here, for the admins.
--
--   from_device_id, to_device_id  the ids (no foreign keys: the audit
--                                 outlives a removed row), with their
--   from_name, to_name            names at the move;
--   moved_by                      who: "an admin", and the admin's own
--                                 phone or browser when it names itself;
--   counts                        what moved, by kind ({"chats": 3, ...});
--   moved_at.
CREATE TABLE IF NOT EXISTS device_moves (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    from_device_id  TEXT NOT NULL,
    to_device_id    TEXT NOT NULL,
    from_name       TEXT,
    to_name         TEXT,
    moved_by        TEXT NOT NULL,
    counts          JSONB NOT NULL DEFAULT '{}'::jsonb,
    moved_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_device_moves_at ON device_moves (moved_at DESC);

-- A private chat belongs to the device AND the person it was created
-- under (owner decision, 1.5.0): the device sees it only while
-- devices.owner_person_id still equals this. Unclaimed, or claimed by
-- someone else, the device sees shared chats only; claimed again by the
-- same person, they come back. Null: created while the device had no
-- owner, visible there only while it stays ownerless. Nothing is deleted
-- by unclaiming, and admins see every chat as before
-- (domovoi/chat_access.py is_mine). A soft reference, no foreign key: a
-- removed person's id never matches a device again.
--
-- chat_threads.person_id (V007) is not this: it names whose profile the
-- chat's model is told about, and isn't set for most chats.
ALTER TABLE chat_threads ADD COLUMN IF NOT EXISTS owner_person_id BIGINT;

-- Existing chats: their device's CURRENT person (null for a device that
-- has none, or an id with no device row).
UPDATE chat_threads t SET owner_person_id = d.owner_person_id
  FROM devices d
 WHERE d.device_id = t.owner_device_id AND t.owner_person_id IS NULL;
