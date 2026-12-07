-- V109 — phone backup: videos go to the Videos folder (1.6.0, owner 2026-12-07).
--
-- A phone's photos (and any other file it backs up) still land in Pictures
-- under "Phone backups/<person>/<device>/<folder>"; its videos land in the
-- Videos folder under the same path (web/backend/api/phone_backup.py,
-- library_for: the media catalogue's video extensions). Each manifest row
-- and each upload in progress says which folder it is relative to:
-- 'pictures' or 'videos'. Every row written before this is a Pictures one
-- (1.6.0 was not released; nothing already backed up is moved).
--
-- IF NOT EXISTS, so a lane patched by hand takes it again cleanly. No
-- semicolon or double dash inside a statement: the test kits split this
-- file naively.

ALTER TABLE phone_backup_files
    ADD COLUMN IF NOT EXISTS library TEXT NOT NULL DEFAULT 'pictures'
    CHECK (library IN ('pictures', 'videos'));

ALTER TABLE phone_backup_uploads
    ADD COLUMN IF NOT EXISTS library TEXT NOT NULL DEFAULT 'pictures'
    CHECK (library IN ('pictures', 'videos'));
