-- V105 — Photos organizing (1.6.0, design note PHOTOS-ORGANIZE §2; owner
-- spec 2026-12-03): albums, favorites, and the indexes the Timeline and
-- More like this read.
--
-- photo_albums: hand-picked collections kept only in this database (the
-- files are never moved or changed). private_to NULL is the whole
-- household's album (the default); a person's id is that person's private
-- album ("Only me"), visible to nobody else, the admin included. Deleting a
-- person deletes their private albums (album rows only, never files) and
-- keeps the household albums they made (created_by goes NULL: then only an
-- admin renames or deletes it).
--
-- photo_album_items: a photo can be in many albums. Both foreign keys
-- cascade: a file deleted through Files or gone past the walker's grace
-- leaves every album with it (its media_items row is deleted). A renamed or
-- moved file keeps its row, so it stays in its albums. A file in a folder
-- that is excluded is parked first (photo_parked, below).
--
-- photo_favorites: each person's own hearts (owner, 2026-12-03): a photo
-- shows who at home liked it, and "Liked by <person>" lists one person's.
-- Only a phone or browser linked to a person hearts; guests and shared
-- screens never see who liked what.
--
-- photo_parked: album memberships and hearts of files taken out of the
-- catalogue by EXCLUDING their folder (not by deleting them). Excluding
-- deletes the media_items rows (and so, by the cascade, the memberships);
-- just before that, they are copied here by (library_id, rel_path). When
-- the folder is included again and the walker lists a file of the same size
-- and fingerprint (at that path, or anywhere in the library: moved while
-- excluded), they are put back and the parked row goes. After a complete
-- walk, a parked row whose path is no longer excluded and that matched
-- nothing is dropped. A file deleted for real
-- (Files, or gone past the walker's grace) is never parked: it leaves its
-- albums and hearts for good, and Files' delete also drops parked rows
-- under the deleted path.

CREATE TABLE IF NOT EXISTS photo_albums (
    id             BIGSERIAL PRIMARY KEY,
    name           TEXT NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 80),
    private_to     INT REFERENCES people(id) ON DELETE CASCADE,
    created_by     INT REFERENCES people(id) ON DELETE SET NULL,
    cover_item_id  BIGINT REFERENCES media_items(id) ON DELETE SET NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_photo_albums_private ON photo_albums (private_to);

CREATE TABLE IF NOT EXISTS photo_album_items (
    album_id  BIGINT NOT NULL REFERENCES photo_albums(id) ON DELETE CASCADE,
    item_id   BIGINT NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
    added_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (album_id, item_id)
);
CREATE INDEX IF NOT EXISTS idx_photo_album_items_item ON photo_album_items (item_id);

CREATE TABLE IF NOT EXISTS photo_favorites (
    person_id  INT    NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    item_id    BIGINT NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
    added_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (person_id, item_id)
);
CREATE INDEX IF NOT EXISTS idx_photo_favorites_item ON photo_favorites (item_id);

CREATE TABLE IF NOT EXISTS photo_parked (
    id          BIGSERIAL PRIMARY KEY,
    library_id  TEXT NOT NULL,
    rel_path    TEXT NOT NULL,
    -- The file as it was: a relink needs the same size, then the same
    -- fingerprint (NULL: never fingerprinted; then the same path and size).
    size_bytes  BIGINT NOT NULL,
    fingerprint TEXT,
    album_id    BIGINT REFERENCES photo_albums(id) ON DELETE CASCADE,
    person_id   INT REFERENCES people(id) ON DELETE CASCADE,
    added_at    TIMESTAMPTZ NOT NULL,
    parked_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((album_id IS NULL) <> (person_id IS NULL))
);
CREATE INDEX IF NOT EXISTS idx_photo_parked_path ON photo_parked (library_id, rel_path);
CREATE UNIQUE INDEX IF NOT EXISTS uq_photo_parked_album ON photo_parked (album_id, library_id, rel_path)
    WHERE album_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_photo_parked_heart ON photo_parked (person_id, library_id, rel_path)
    WHERE person_id IS NOT NULL;

-- The Timeline: date taken (the file's time when nothing better is known),
-- newest first, the id as the tie-break; files in their grace period left out.
CREATE INDEX IF NOT EXISTS idx_media_items_when
    ON media_items ((coalesce(taken_at, to_timestamp(mtime))) DESC, id DESC)
    WHERE missing_since IS NULL;

-- More like this: a photo's tags.
CREATE INDEX IF NOT EXISTS idx_media_frames_tags ON media_frames USING gin (tags)
    WHERE idx = 0 AND at_s IS NULL;

-- The Home card "On this day" is off until an admin turns it on.
INSERT INTO household_settings (key, value)
VALUES ('photos', '{"memories_on_home": false}'::jsonb)
ON CONFLICT (key) DO NOTHING;
