-- V112 — HEIC photos paired with their JPEG copy (1.6.0; design note
-- 1.6.0/FRIEND-SHARES.md section 1.3, owner question 18).
--
-- The house never decodes HEIC itself (there is no permissively licensed
-- decoder). The phones upload a HEIC photo together with a JPEG copy of the
-- same name. The walker pairs them (domovoi/media_understanding/catalog.py
-- pair_heic): IMG_1.HEIC with IMG_1.jpg in the same folder.
--
-- media_items.paired_jpeg_id: set on the HEIC row, naming the JPEG row.
-- Photos lists skip a HEIC row that has a pair (it shows one picture: the
-- JPEG), and thumbnails, understanding and friend shares use the JPEG.
-- Deleting the JPEG's row unpairs the HEIC (SET NULL); a HEIC with no pair
-- stays as before.
--
-- (P3's received-file flags take V113 or later.)
--
-- IF NOT EXISTS throughout. No semicolon or double dash inside a
-- statement: the test kits split this file naively.

ALTER TABLE media_items ADD COLUMN IF NOT EXISTS paired_jpeg_id BIGINT
    REFERENCES media_items (id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_media_items_paired_jpeg ON media_items (paired_jpeg_id)
    WHERE paired_jpeg_id IS NOT NULL;
