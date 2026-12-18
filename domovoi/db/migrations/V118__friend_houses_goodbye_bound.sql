-- V118 — A removal notice is bound to the friendship it ends (1.6.0,
-- Testing r20).
--
-- A notice whose ack was lost stayed queued, was sent again after the two
-- houses became friends again, and ended the NEW friendship. Now the
-- notice names the friendship it ends (a tag both houses derive from that
-- friendship's code, signed in the envelope), a new friendship drops any
-- notice still queued for that house, and the retries back off and stop.
--
-- friend_houses_goodbyes gains:
--   word_known    the friend's CAPS had said it reads the notice
--                 (core_unfriend) when it was removed. FALSE: removed in a
--                 friendship's first moments, before its CAPS came; the
--                 notice waits for that CAPS (the house may still call
--                 this one to say it, CAPS and PING only), then goes.
--   reach_public  what lets that house's Tor reach this one while its
--                 word is awaited (the public half of the key this house
--                 gave it); NULL once not needed.
--   sent_once     the notice went out at least once without its ack: a
--                 later call that the house refuses at the handshake means
--                 it already applied it.
--   next_at       when the retry pass tries it next (backoff).
--
-- IF NOT EXISTS throughout. No semicolon or double dash inside a
-- statement: the test kits split this file naively.

ALTER TABLE friend_houses_goodbyes ADD COLUMN IF NOT EXISTS word_known BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE friend_houses_goodbyes ADD COLUMN IF NOT EXISTS reach_public BYTEA
    CHECK (reach_public IS NULL OR octet_length(reach_public) = 32);
ALTER TABLE friend_houses_goodbyes ADD COLUMN IF NOT EXISTS sent_once BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE friend_houses_goodbyes ADD COLUMN IF NOT EXISTS next_at TIMESTAMPTZ NOT NULL DEFAULT now();
