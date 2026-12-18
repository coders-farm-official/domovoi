-- V116 — phone backup of edits (1.6.0; design note 1.6.0/HEIC-ON-PHONE.md
-- sections 2b and 6, owner answers 2026-12-08).
--
-- A phone backs up the original as shot, its JPEG copy, and the latest
-- edit as "<stem>-edited.jpg" beside them. A new edit takes the place of
-- the phone's own earlier edit (no "(earlier)" file), and Revert removes
-- it. The guards are in web/backend/api/phone_backup.py (replaceable):
-- only an "-edited" name, only a file this phone's backup wrote for this
-- person in this folder, only while it is still exactly the bytes written.
--
-- phone_backup_uploads.replaces_sha256: the bytes an upload takes the
-- place of (null: a plain upload). Checked again when the upload finishes,
-- so a file changed on the house meanwhile is never overwritten: the
-- finish refuses with not_replaceable and the phone sends it again as a
-- plain upload (the same upload, resumed).
--
-- media_items.paired_jpeg_id (V112) now also names the photo an edit
-- stands for: in one folder <stem>.<ext>, <stem>.jpg and <stem>-edited.jpg
-- are one photo (and <name>, <name>.jpg, <name>-edited.jpg, the name kept
-- whole when <stem>.jpg was taken). Every member but the one Photos shows
-- (the edit, else the JPEG copy, else the original) points at the shown
-- one (domovoi/media_understanding/catalog.py pair_photos). Only machine
-- results of a hidden member are dropped and made again for the shown
-- one; what people did follows the shown member (catalog.carry_marks):
-- hearts, album memberships and covers move to it, merged.
--
-- media_faces.carried_from: a face a person confirmed or corrected, moved
-- from the member it was detected on (this item) to the member shown. It
-- is matched with a face found on the shown file, which takes its person,
-- confirmation and rejections (faces.match_carried); one that matches
-- nothing goes back to the member it came from and stays there, marked.
-- Null: an ordinary face. Deleting the member it came from sets it null.
--
-- (V115 is the greetings migration, built at the same time.)
--
-- IF NOT EXISTS throughout. No semicolon or double dash inside a
-- statement: the test kits split this file naively.

ALTER TABLE phone_backup_uploads ADD COLUMN IF NOT EXISTS replaces_sha256 TEXT
    CHECK (replaces_sha256 IS NULL OR replaces_sha256 ~ '^[0-9a-f]{64}$');

ALTER TABLE media_faces ADD COLUMN IF NOT EXISTS carried_from BIGINT
    REFERENCES media_items (id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_media_faces_carried ON media_faces (item_id)
    WHERE carried_from IS NOT NULL;
