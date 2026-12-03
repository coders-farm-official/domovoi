-- V107 — whole-house backups (1.6.0, plan item 5; domovoi/house_backup/).
--
-- house_backups: one row per "Back up now" that finished, well or not, so
-- Settings → System → Backup & move and "Is my house OK?" can say when the
-- last backup was made and whether it worked. A row is written after the
-- archive is complete (or has failed), so a backup never lists itself.
--
--   made_at         when the backup finished
--   ok              whether the archive was written and renamed into place
--   size_bytes      the archive's size (NULL when it failed)
--   location_label  where it went, in words for the page ("USB drive SAM"),
--                   or the folder; never a password
--   file_name       the archive's file name (NULL when it failed)
--   encrypted       a password was set
--   include_media   the media folders went in
--   error           the plain reason it failed (NULL when ok)
--
-- No person is recorded: backups are the house's. Old rows are pruned by
-- the writer (the newest 50 kept).
-- IF NOT EXISTS, so a lane patched by hand takes it again cleanly. No
-- semicolon or double dash inside a statement: the test kits split this
-- file naively.

CREATE TABLE IF NOT EXISTS house_backups (
    id              BIGSERIAL PRIMARY KEY,
    made_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    ok              BOOLEAN NOT NULL,
    size_bytes      BIGINT CHECK (size_bytes IS NULL OR size_bytes >= 0),
    location_label  TEXT NOT NULL CHECK (char_length(location_label) <= 300),
    file_name       TEXT CHECK (file_name IS NULL OR char_length(file_name) <= 200),
    encrypted       BOOLEAN NOT NULL DEFAULT FALSE,
    include_media   BOOLEAN NOT NULL DEFAULT TRUE,
    error           TEXT CHECK (error IS NULL OR char_length(error) <= 500)
);

CREATE INDEX IF NOT EXISTS house_backups_made_at_idx ON house_backups (made_at DESC);
