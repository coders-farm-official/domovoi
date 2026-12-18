-- V113 — Files between friend houses: the received mark (1.6.0, P3;
-- design note 1.6.0/FRIEND-SHARES.md sections 1.7, 2.4 and 5.1, security
-- design read F1 and F2).
--
-- friend_received_files: one row per file in Files that came from a friend
-- house, or that Files made from one. Keyed by where the file is: its
-- library (the real library id, so Documents and Other are one) and its
-- path inside it.
--   friend_id, house_key, friend_name   who sent it (the name as this house
--                  called the friend; the row outlives the friendship).
--   share_id       the share that carried it (NULL for one Files made).
--   flag           none, program, locked (a zip with a password), nested
--                  (a zip inside a zip) or old_office (.doc, .xls, .ppt):
--                  the receiver's own check (FRIEND-SHARES 2.2).
--   rebuilt        TRUE for a photo this house rebuilt from its pixels on
--                  arrival (P2): its bytes are this house's own encoding.
--                  FALSE for a file whose bytes are the friend's.
--   derived_from   the row a zip, copy, import or extract was made from
--                  (NULL for what arrived itself).
--
-- What the mark does, wherever the file is moved (owner question 8,
-- security F1, F2):
--   * every send path leaves it out (409 received_item when only marked
--     items were named), and Files shows "Make my own copy" instead of
--     "Send to a friend";
--   * while a row with rebuilt FALSE names a file, the house's own readers
--     stay away: no thumbnail or poster made in core, no catalogue entry
--     (so no photo understanding), no text extraction, no reading aloud,
--     no printing and no editor that parses it on the server.
-- Files' move keeps the rows right, delete drops them; compress, import
-- and extract add rows for what they make. Only "Make my own copy" makes a
-- file with no row.
--
-- The P2 rows: every photo already received (friend_shared_photos,
-- direction 'in') gets its row here too, so a Files move or copy of it
-- keeps the mark (the TODO of the security review of 1d1a1e528, item 8).
--
-- friend_share_items: the flag gains old_office, a file's staged copy in
-- the outbox is named <share>-<index>.bin, and strip_location says the
-- sheet promised the file goes without its location.
--
-- IF NOT EXISTS throughout. No semicolon or double dash inside a
-- statement: the test kits split this file naively.

CREATE TABLE IF NOT EXISTS friend_received_files (
    id            BIGSERIAL PRIMARY KEY,
    library_id    TEXT NOT NULL CHECK (length(library_id) BETWEEN 1 AND 200),
    rel_path      TEXT NOT NULL CHECK (length(rel_path) BETWEEN 1 AND 4096),
    friend_id     TEXT REFERENCES friend_houses_friends (id) ON DELETE SET NULL,
    house_key     BYTEA CHECK (house_key IS NULL OR octet_length(house_key) = 32),
    friend_name   TEXT NOT NULL CHECK (length(friend_name) BETWEEN 1 AND 60),
    share_id      BYTEA REFERENCES friend_shares (id) ON DELETE SET NULL,
    flag          TEXT NOT NULL DEFAULT 'none'
                  CHECK (flag IN ('none', 'program', 'locked', 'nested', 'old_office')),
    rebuilt       BOOLEAN NOT NULL DEFAULT FALSE,
    derived_from  BIGINT REFERENCES friend_received_files (id) ON DELETE SET NULL,
    received_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (library_id, rel_path)
);

-- Paths are compared NFC and lower case (a Mac's APFS and FAT, exFAT and
-- NTFS drives open a file however its name is cased or composed).
CREATE INDEX IF NOT EXISTS friend_received_files_key_idx
    ON friend_received_files (library_id, lower(normalize(rel_path, NFC)) text_pattern_ops);
CREATE INDEX IF NOT EXISTS friend_received_files_friend_idx
    ON friend_received_files (house_key);

ALTER TABLE friend_share_items DROP CONSTRAINT IF EXISTS friend_share_items_flag_check;
ALTER TABLE friend_share_items ADD CONSTRAINT friend_share_items_flag_check
    CHECK (flag IN ('none', 'program', 'locked', 'nested', 'old_office'));
-- strip_location: the send sheet promised "Location removed" for this
-- file: it goes cleaned, or not at all.
ALTER TABLE friend_share_items ADD COLUMN IF NOT EXISTS strip_location BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE friend_share_items DROP CONSTRAINT IF EXISTS friend_share_items_staged_check;
ALTER TABLE friend_share_items ADD CONSTRAINT friend_share_items_staged_check
    CHECK (staged IS NULL OR staged ~ '^[0-9a-f]{32}-[0-9]{1,3}\.(jpg|png|bin)$');

INSERT INTO friend_received_files (library_id, rel_path, friend_id, house_key, friend_name, share_id, rebuilt)
SELECT DISTINCT ON (m.library_id, m.rel_path) m.library_id, m.rel_path, fp.friend_id, fp.house_key,
       fp.friend_name, fp.share_id, TRUE
FROM friend_shared_photos fp JOIN media_items m ON m.id = fp.item_id
WHERE fp.direction = 'in'
ORDER BY m.library_id, m.rel_path, fp.id
ON CONFLICT (library_id, rel_path) DO NOTHING;
