-- V101 — phone backup (1.6.0, plan item 10).
--
-- A paired phone copies chosen folders to the house, one way only. The
-- files land in the Pictures folder under "Phone backups/<person>/<device>/
-- <folder>" (web/backend/phone_backup.py), visible to the household in
-- Files and, for photos and videos, in Photos. Deleting on the phone never
-- deletes on the house.
--
-- phone_backup_limits: each person's limit, in bytes. The default (the
-- smaller of 50 GB and a tenth of the free disk space) is computed ONCE,
-- the first time it is needed, and stored here with set_by = 'default', so
-- it never changes silently as the disk fills. An admin changes it in
-- Settings -> Household -> People (set_by = 'admin').
--
-- phone_backup_devices: one row per (phone, person). The folder names on
-- disk are chosen once, here, so renaming the person or the phone later
-- doesn't split a backup in two.
--
-- phone_backup_folders: the folders a phone backs up, by the phone's own
-- key for each (an Android folder pick, the iPhone's Photos library) and
-- the folder name it has on the house.
--
-- phone_backup_files: the manifest. One row per file a phone has backed
-- up, by its path inside the folder: its sha256, size and time on the
-- phone, and where it landed (stored_rel, relative to the Pictures folder).
-- stored_stamp is that file's inode, size and modification time when it was
-- written: a file someone replaced or changed since (in Files, by hand)
-- no longer matches it, so it is never taken for the backed-up copy. A
-- previous version kept beside a changed file has a rel_path starting with
-- '/', which no phone path can.
--
-- phone_backup_uploads: the resumable uploads in progress. part_name is the
-- hidden staging file the bytes go to until the upload is finished.
--
-- IF NOT EXISTS, so a lane patched by hand takes it again cleanly. No
-- semicolon or double dash inside a statement: the test kits split this
-- file naively.

CREATE TABLE IF NOT EXISTS phone_backup_limits (
    person_id   INTEGER PRIMARY KEY REFERENCES people(id) ON DELETE CASCADE,
    limit_bytes BIGINT NOT NULL CHECK (limit_bytes >= 0),
    set_by      TEXT NOT NULL DEFAULT 'default' CHECK (set_by IN ('default', 'admin')),
    set_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS phone_backup_devices (
    id             BIGSERIAL PRIMARY KEY,
    device_id      TEXT NOT NULL,
    person_id      INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    person_dir     TEXT NOT NULL,
    device_dir     TEXT NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_backup_at TIMESTAMPTZ,
    UNIQUE (device_id, person_id)
);

CREATE TABLE IF NOT EXISTS phone_backup_folders (
    id               BIGSERIAL PRIMARY KEY,
    backup_device_id BIGINT NOT NULL REFERENCES phone_backup_devices(id) ON DELETE CASCADE,
    phone_key        TEXT NOT NULL,
    label            TEXT NOT NULL,
    dir_name         TEXT NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (backup_device_id, phone_key)
);

CREATE TABLE IF NOT EXISTS phone_backup_files (
    id           BIGSERIAL PRIMARY KEY,
    folder_id    BIGINT NOT NULL REFERENCES phone_backup_folders(id) ON DELETE CASCADE,
    rel_path     TEXT NOT NULL,
    sha256       TEXT NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size_bytes   BIGINT NOT NULL CHECK (size_bytes >= 0),
    phone_mtime  TIMESTAMPTZ,
    stored_rel   TEXT NOT NULL,
    stored_stamp TEXT NOT NULL,
    backed_up_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (folder_id, rel_path)
);

CREATE INDEX IF NOT EXISTS idx_phone_backup_files_sha ON phone_backup_files (sha256);

CREATE TABLE IF NOT EXISTS phone_backup_uploads (
    id          TEXT PRIMARY KEY,
    folder_id   BIGINT NOT NULL REFERENCES phone_backup_folders(id) ON DELETE CASCADE,
    device_id   TEXT NOT NULL,
    rel_path    TEXT NOT NULL,
    sha256      TEXT NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size_bytes  BIGINT NOT NULL CHECK (size_bytes >= 0),
    phone_mtime TIMESTAMPTZ,
    received    BIGINT NOT NULL DEFAULT 0,
    part_name   TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (folder_id, rel_path, sha256)
);

CREATE INDEX IF NOT EXISTS idx_phone_backup_uploads_device ON phone_backup_uploads (device_id);
