-- V111 — Shared albums between friend houses, kept in step one way (1.6.0,
-- P2; design note 1.6.0/FRIEND-SHARES.md sections 1.1 and 5.1).
--
-- A household or private album here can be shared with one friend house.
-- That house keeps its own copy, as an album in its own Photos, and the
-- copy follows this one: photos added here arrive there, photos taken out
-- here leave there. One way only in 1.6.0 (owner question 5).
--
-- It reuses the shared-state layer of shared lists (V069): a space of kind
-- 'album', with the ops share, add, remove, title and leave. The receiving
-- house applies only ops whose author is the space's origin house.
--
-- friend_houses_spaces gains:
--   kind 'album'.
--   local_album_id   the album it is linked to here (unique while active,
--                    like local_list_id). Changes from the friend only ever
--                    touch this one album.
--   their_title      the name the sharing house gives it now ("<friend>
--                    calls it <name>"); the copy here keeps its own name.
-- friend_houses_space_ops.op also allows 'title'.
--
-- friend_shared_photos: one row per photo of a shared album or a one-off
-- send, either direction.
--   direction   'out': a photo of this house, by its photo id for that
--               friend. 'in': a photo received from that friend.
--   space_id    the shared album; NULL for one-off photos.
--   photo_id    16 bytes, keyed per friend by the sending house.
--   item_id     the local media_items row (set NULL when the file goes).
--   state       queued, offered, here (it arrived, or for 'out' it was
--               sent), removed (taken out at the source), hidden (deleted
--               here: never sent again, and the sender isn't told).
--   share_id    the share that carried it.
-- A row with direction 'in' is what marks a photo as RECEIVED: no "Send to
-- a friend" on it, it is left out of this house's shared albums, its faces
-- go under a "From <friend>" heading. "Make my own copy" makes a new file
-- and a new media_items row with no row here.
--
-- face_groups.from_house (owner question 17, guardrails a, c, f): the
-- friend house whose received photos a group of faces comes from; NULL for
-- this house's own. Faces in received photos are grouped only among
-- themselves, per friend, never suggested as one of this house's people
-- (so never linked to a child's rules by accident), and show in People
-- under a "From <friend>" heading until someone here names or merges them
-- by hand. Their face data goes with the photos (the media_items cascade)
-- or the friendship (domovoi/friend_houses/shares.py).
--
-- IF NOT EXISTS throughout. No semicolon or double dash inside a
-- statement: the test kits split this file naively.

ALTER TABLE friend_houses_spaces DROP CONSTRAINT IF EXISTS friend_houses_spaces_kind_check;
ALTER TABLE friend_houses_spaces ADD CONSTRAINT friend_houses_spaces_kind_check
    CHECK (kind IN ('list', 'album'));
ALTER TABLE friend_houses_spaces ADD COLUMN IF NOT EXISTS local_album_id BIGINT
    REFERENCES photo_albums (id) ON DELETE SET NULL;
ALTER TABLE friend_houses_spaces ADD COLUMN IF NOT EXISTS their_title TEXT
    CHECK (their_title IS NULL OR length(their_title) BETWEEN 1 AND 80);

CREATE UNIQUE INDEX IF NOT EXISTS friend_houses_spaces_album_idx
    ON friend_houses_spaces (local_album_id) WHERE local_album_id IS NOT NULL AND state = 'active';

ALTER TABLE friend_houses_space_ops DROP CONSTRAINT IF EXISTS friend_houses_space_ops_op_check;
ALTER TABLE friend_houses_space_ops ADD CONSTRAINT friend_houses_space_ops_op_check
    CHECK (op IN ('share', 'add', 'text', 'done', 'remove', 'leave', 'title'));

CREATE TABLE IF NOT EXISTS friend_shared_photos (
    id          BIGSERIAL PRIMARY KEY,
    direction   TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    house_key   BYTEA NOT NULL CHECK (octet_length(house_key) = 32),
    friend_id   TEXT REFERENCES friend_houses_friends (id) ON DELETE SET NULL,
    friend_name TEXT NOT NULL CHECK (length(friend_name) BETWEEN 1 AND 60),
    space_id    BYTEA REFERENCES friend_houses_spaces (id) ON DELETE SET NULL,
    photo_id    BYTEA NOT NULL CHECK (octet_length(photo_id) = 16),
    item_id     BIGINT REFERENCES media_items (id) ON DELETE SET NULL,
    state       TEXT NOT NULL CHECK (state IN ('queued', 'offered', 'here', 'removed', 'hidden')),
    share_id    BYTEA REFERENCES friend_shares (id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One row per photo per friend and direction outside albums, and one per
-- album: the same photo in two shared albums is stored once and sits in both.
CREATE UNIQUE INDEX IF NOT EXISTS friend_shared_photos_space_uq
    ON friend_shared_photos (direction, house_key, space_id, photo_id) WHERE space_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS friend_shared_photos_loose_uq
    ON friend_shared_photos (direction, house_key, photo_id) WHERE space_id IS NULL;
CREATE INDEX IF NOT EXISTS friend_shared_photos_item_idx
    ON friend_shared_photos (item_id) WHERE item_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS friend_shared_photos_house_idx
    ON friend_shared_photos (house_key, photo_id);

-- friend_shared_album_skips: photos of a shared album that can't go (a
-- received photo, a HEIC with no JPEG copy, one that doesn't rebuild): the
-- album's sync passes them over instead of offering them again and again.
-- A photo taken out of the album leaves this list, so putting it back
-- tries again.
CREATE TABLE IF NOT EXISTS friend_shared_album_skips (
    space_id  BYTEA NOT NULL REFERENCES friend_houses_spaces (id) ON DELETE CASCADE,
    item_id   BIGINT NOT NULL REFERENCES media_items (id) ON DELETE CASCADE,
    why       TEXT NOT NULL CHECK (why IN ('received', 'heic', 'refused')),
    added_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (space_id, item_id)
);

ALTER TABLE face_groups ADD COLUMN IF NOT EXISTS from_house BYTEA
    CHECK (from_house IS NULL OR octet_length(from_house) = 32);
