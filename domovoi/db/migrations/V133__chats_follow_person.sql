-- Chats follow a signed-in person (owner decision 2026-12-28; design:
-- chats made on a CONFIRMED sign-in are listed on that person's other
-- confirmed devices). The rule is domovoi/chat_access.py; who is confirmed,
-- web/backend/api/devices.py apply_claim.
--
-- devices.chats_person_id: the person this device's sign-in is confirmed
-- for. It counts only while it equals owner_person_id.
-- chat_threads.follow_person_id: the person a chat follows, set when it is
-- created on a confirmed device; NULL: it stays on its device.
-- Soft references, no foreign keys (as V090's owner_person_id).
ALTER TABLE chat_threads ADD COLUMN IF NOT EXISTS follow_person_id BIGINT;
CREATE INDEX IF NOT EXISTS idx_chat_threads_follow
    ON chat_threads (follow_person_id, archived, updated_at DESC)
    WHERE follow_person_id IS NOT NULL;

-- The column and its backfill happen together, once: run again, this does
-- nothing (a second backfill would confirm sign-ins made since the update
-- that were deliberately left unconfirmed).
--
-- Which sign-ins that exist now count as confirmed. Only ones that can be
-- SHOWN to pass the runtime rule:
--   the device claimed the person itself or was approved (a claim time AND
--   a claim key: a link an admin made on another device has its key wiped),
--   no admin placed or replaced its device key since (a new key ends a
--   confirmation), and one of:
--     it is the ONLY device linked to the person (nothing else to show to;
--       only in a house with an admin);
--     its sign-in was approved, not by an admin, by another of that
--       person's devices which is the oldest sign-in among theirs, signed in
--       after the house's admin password was set up (first setup, or the
--       last --reset-admin; admin_auth.created_at, so never during first run or
--       a reset window, when anyone on the LAN could make a link; a password
--       change does not count), was never
--       linked to them by an admin's yes, and has had no key placed by an
--       admin since;
--     it is the person's OLDEST sign-in (owner decision 2026-12-29: the
--       device trusted to vouch for others is itself confirmed), on the same
--       terms: signed in after the admin password was set up, never
--       linked by an admin's yes (an admin-set link has no claim key, and an
--       admin-placed key at any time refuses it, and an approver too). Accepted: an admin's own browser
--       linked as someone before they had any device is their oldest sign-in;
--     it is the device that asked to add the person ("Someone new": there
--       was nobody to show anything of), after the admin password was
--       set up (not during first run or a reset window).
-- Everything else stays unconfirmed, even a device that in fact said "this
-- is me" itself: unless it is the oldest, the history does not tell it
-- from an admin's own browser saying the same. It shows the "doesn't show
-- your chats from other devices" note until confirmed again.
-- Old chats get NO backfill: nothing already written appears anywhere new.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                  WHERE table_schema = current_schema()
                    AND table_name = 'devices' AND column_name = 'chats_person_id') THEN
    ALTER TABLE devices ADD COLUMN chats_person_id BIGINT;

    UPDATE devices d SET chats_person_id = d.owner_person_id
     WHERE d.owner_person_id IS NOT NULL AND d.owner_claimed_at IS NOT NULL
       AND d.claim_key_hash IS NOT NULL
       AND d.device_key_hash IS NOT NULL AND NOT d.shared_screen
       AND NOT EXISTS (
           SELECT 1 FROM claim_requests k
            WHERE k.asker_device_id = d.device_id AND k.kind = 'device_key'
              AND k.status = 'collected' AND (k.answered_by_admin OR k.prior_key_hash IS NOT NULL)
              AND k.collected_at > d.owner_claimed_at)
       AND (
           (EXISTS (SELECT 1 FROM admin_auth WHERE id = 1) AND NOT EXISTS (
               SELECT 1 FROM devices o
                WHERE o.owner_person_id = d.owner_person_id AND o.device_id <> d.device_id))
           OR EXISTS (
               SELECT 1 FROM claim_requests c JOIN devices a ON a.device_id = c.answered_by_device_id
                WHERE c.asker_device_id = d.device_id AND c.person_id = d.owner_person_id
                  AND c.kind = 'claim' AND c.status = 'collected' AND c.collected_at = d.owner_claimed_at
                  AND NOT c.answered_by_admin
                  AND a.device_id <> d.device_id AND a.owner_person_id = d.owner_person_id
                  AND a.claim_key_hash IS NOT NULL AND a.device_key_hash IS NOT NULL
                  AND NOT a.shared_screen AND a.owner_claimed_at < d.owner_claimed_at
                  AND a.owner_claimed_at > (SELECT created_at FROM admin_auth WHERE id = 1)
                  AND NOT EXISTS (
                      SELECT 1 FROM devices o
                       WHERE o.owner_person_id = a.owner_person_id
                         AND o.device_id NOT IN (a.device_id, d.device_id)
                         AND (o.owner_claimed_at IS NULL OR o.owner_claimed_at < a.owner_claimed_at))
                  AND NOT EXISTS (
                      SELECT 1 FROM claim_requests b
                       WHERE b.asker_device_id = a.device_id AND b.person_id = a.owner_person_id
                         AND b.kind = 'claim' AND b.status = 'collected' AND b.answered_by_admin)
                  AND NOT EXISTS (
                      SELECT 1 FROM claim_requests k
                       WHERE k.asker_device_id = a.device_id AND k.kind = 'device_key'
                         AND k.status = 'collected' AND (k.answered_by_admin OR k.prior_key_hash IS NOT NULL)))
           OR (d.owner_claimed_at > (SELECT created_at FROM admin_auth WHERE id = 1)
               AND NOT EXISTS (
                   SELECT 1 FROM devices o
                    WHERE o.owner_person_id = d.owner_person_id AND o.device_id <> d.device_id
                      AND (o.owner_claimed_at IS NULL OR o.owner_claimed_at <= d.owner_claimed_at))
               AND NOT EXISTS (
                   SELECT 1 FROM claim_requests b
                    WHERE b.asker_device_id = d.device_id AND b.person_id = d.owner_person_id
                      AND b.kind = 'claim' AND b.status = 'collected' AND b.answered_by_admin)
               AND NOT EXISTS (
                   SELECT 1 FROM claim_requests k
                    WHERE k.asker_device_id = d.device_id AND k.kind = 'device_key'
                      AND k.status = 'collected' AND (k.answered_by_admin OR k.prior_key_hash IS NOT NULL)))
           OR (d.owner_claimed_at > (SELECT created_at FROM admin_auth WHERE id = 1) AND EXISTS (
               SELECT 1 FROM claim_requests n
                WHERE n.asker_device_id = d.device_id AND n.person_id = d.owner_person_id
                  AND n.kind = 'new_person' AND n.status = 'collected'
                  AND COALESCE(n.collected_at, n.answered_at) = d.owner_claimed_at)));
  END IF;
END
$$;
