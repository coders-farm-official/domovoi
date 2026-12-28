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
ALTER TABLE devices      ADD COLUMN IF NOT EXISTS chats_person_id  BIGINT;
ALTER TABLE chat_threads ADD COLUMN IF NOT EXISTS follow_person_id BIGINT;
CREATE INDEX IF NOT EXISTS idx_chat_threads_follow
    ON chat_threads (follow_person_id, archived, updated_at DESC)
    WHERE follow_person_id IS NOT NULL;

-- Sign-ins that exist now count as confirmed when the device made them
-- itself or had them approved: it has a claim time AND a claim key (an
-- admin-set link, one made on another device before setup included, has
-- its key wiped). Not one whose device key an admin placed or replaced
-- after the claim: a new key ends a confirmation. Old chats get NO
-- backfill: nothing already written appears anywhere new.
UPDATE devices SET chats_person_id = owner_person_id
 WHERE owner_person_id IS NOT NULL AND owner_claimed_at IS NOT NULL
   AND claim_key_hash IS NOT NULL
   AND device_key_hash IS NOT NULL AND NOT shared_screen
   AND NOT EXISTS (
       SELECT 1 FROM claim_requests c
        WHERE c.asker_device_id = devices.device_id AND c.kind = 'device_key'
          AND c.status = 'collected' AND (c.answered_by_admin OR c.prior_key_hash IS NOT NULL)
          AND c.collected_at > devices.owner_claimed_at
   );
