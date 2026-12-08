-- V114 — calls at home, phase C1 (1.6.0; design note 1.6.0/CALLS.md).
--
-- (V113 is P3's, friend files, built on another branch at the same time.)
--
-- "Domovoi, call Mom" rings every phone Mom claimed that is connected to
-- the house right now; the first to answer wins and the room says who
-- answered. "Call the kitchen" is another way to say "drop in on the
-- kitchen". The rules live in domovoi/calls_store.py (both processes) and
-- domovoi/calls.py (the core's ringing); docs/SECURITY_PRIVACY.md, "Calls",
-- says them in plain words.
--
-- devices.ring_key_pub: the public half (32 bytes, base64url, 43
-- characters) of the Ed25519 key a phone makes when calls are first turned
-- on for it (POST /api/calls/ring-key, home network only, with its device
-- key). /v1/calls/listen and the call audio socket ask for a signature
-- with it over a fresh challenge. ring_key_at: when it was registered. A
-- ring key counts only while ring_key_at is no older than the device's
-- key (devices.device_key_at) and newer than the household token's last
-- change (household_device_tokens.rotated_at): a device key reset or a
-- new household token drops it without another write. Removing the device
-- removes it. Never logged.
--
-- call_prefs: a person's own ringing choices, and the admin's switch.
--   rooms_can_ring   "Rooms can ring me" (on unless the person turns it off)
--   dnd_until        "Don't ring me" until then ('infinity': until they
--                    turn it back on); null or past: off
--   admin_off        an admin turned ringing off for this person
-- No row means the defaults: ringing on, no "Don't ring me".
--
-- rooms.calls_ask_first: "Ask first for calls from away and in quiet
-- hours", off by default (owner, 2026-12-07). On, a call into the room
-- during its quiet hours rings first, whatever the accept mode.
--
-- dropin_calls grows into the call log: who, which room, when and how it
-- ended. Never audio, never an address, a key or a token.
--   kind               'room_room', 'phone_room' or 'room_person'
--   caller_person_id   who called, when the house knows (a phone's claim)
--   callee_person_id   the person a room rang
--   caller_device_id   the phone that called (phone_room)
--   answered_device_id the phone that answered (room_person)
--   via                how the audio went: 'lan' (C1), later 'direct'
--   future_proof       later phases; false at home
--   answered_at        when the call opened
--   end_reason         how it ended, in a word (domovoi/calls_store.py
--                      OUTCOMES)
-- status gains 'ringing', 'missed', 'refused' and 'cancelled'. Nothing
-- here records when a phone could be rung: that is worked out live and
-- kept only in memory (CALLS.md 5.5, limit 3).
--
-- IF NOT EXISTS throughout. No semicolon or double dash inside a
-- statement: the test kits split this file naively.

ALTER TABLE devices ADD COLUMN IF NOT EXISTS ring_key_pub TEXT;
ALTER TABLE devices ADD COLUMN IF NOT EXISTS ring_key_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS call_prefs (
    person_id       BIGINT      PRIMARY KEY REFERENCES people(id) ON DELETE CASCADE,
    rooms_can_ring  BOOLEAN     NOT NULL DEFAULT TRUE,
    dnd_until       TIMESTAMPTZ,
    admin_off       BOOLEAN     NOT NULL DEFAULT FALSE,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE rooms ADD COLUMN IF NOT EXISTS calls_ask_first BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE dropin_calls ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'room_room';
ALTER TABLE dropin_calls ADD COLUMN IF NOT EXISTS caller_person_id BIGINT REFERENCES people(id) ON DELETE SET NULL;
ALTER TABLE dropin_calls ADD COLUMN IF NOT EXISTS callee_person_id BIGINT REFERENCES people(id) ON DELETE SET NULL;
ALTER TABLE dropin_calls ADD COLUMN IF NOT EXISTS caller_device_id TEXT;
ALTER TABLE dropin_calls ADD COLUMN IF NOT EXISTS answered_device_id TEXT;
ALTER TABLE dropin_calls ADD COLUMN IF NOT EXISTS via TEXT;
ALTER TABLE dropin_calls ADD COLUMN IF NOT EXISTS future_proof BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE dropin_calls ADD COLUMN IF NOT EXISTS answered_at TIMESTAMPTZ;
ALTER TABLE dropin_calls ADD COLUMN IF NOT EXISTS end_reason TEXT;

ALTER TABLE dropin_calls DROP CONSTRAINT IF EXISTS dropin_calls_status_chk;
ALTER TABLE dropin_calls ADD CONSTRAINT dropin_calls_status_chk
    CHECK (status IN ('active', 'ended', 'declined', 'failed', 'timed_out',
                      'ringing', 'missed', 'refused', 'cancelled'));

ALTER TABLE dropin_calls DROP CONSTRAINT IF EXISTS dropin_calls_kind_chk;
ALTER TABLE dropin_calls ADD CONSTRAINT dropin_calls_kind_chk
    CHECK (kind IN ('room_room', 'phone_room', 'room_person'));

ALTER TABLE dropin_calls DROP CONSTRAINT IF EXISTS dropin_calls_via_chk;
ALTER TABLE dropin_calls ADD CONSTRAINT dropin_calls_via_chk
    CHECK (via IS NULL OR via IN ('lan', 'direct', 'none'));

CREATE INDEX IF NOT EXISTS idx_dropin_calls_caller_person ON dropin_calls (caller_person_id, started_at DESC)
    WHERE caller_person_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_dropin_calls_callee_person ON dropin_calls (callee_person_id, started_at DESC)
    WHERE callee_person_id IS NOT NULL;
