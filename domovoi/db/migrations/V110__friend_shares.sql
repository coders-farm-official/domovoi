-- V110 — Photos and files between friend houses: the share records (1.6.0,
-- P2 and P3; design note 1.6.0/FRIEND-SHARES.md section 5.1).
--
-- A share is one offer of photos (P2) or files (P3) between this house and
-- one friend house, in either direction. The offer itself is a small signed
-- KIND_SHARE envelope over Tor (domovoi/friend_houses/share_wire.py); the
-- photos and files move only over fast transfer, never over Tor.
-- domovoi/friend_houses/shares.py is the only writer.
--
-- friend_shares, one row per share:
--   id             16 random bytes chosen by the sending house.
--   direction      'out' (this house sends) or 'in'.
--   purpose        'photos' | 'files'.
--   friend_id      the friend while it is one (NULL after an unfriending:
--                  the record outlives it, like messages).
--   house_key, friend_name   copied in, so the history reads the same later.
--   space_id       the shared album (photos in an album); NULL for one-off
--                  photos and for files.
--   person_id      out: the person here who sent it.
--   sender_handle, sender_name   in: the 16-byte handle and the name the
--                  friend's house gave its sender (signed by that house,
--                  not by the person).
--   state          offered (waiting for the friend), waiting (accepted,
--                  waiting for a direct connection or a turn), checking (out:
--                  waiting for an adult to check photos of children),
--                  accepted, moving, paused (a daily limit), done,
--                  declined, cancelled, expired, failed.
--   reason         the plain reason's code (direct_wire.REASON_CODES).
--   hashlist_sha256  the SHA-256 of the share's index (each item's size and
--                  chunk-hash digest), carried in the signed offer.
--   offer          in: the signed offer envelope, kept as evidence.
--   note           the sender's note (files), cleaned like message text.
--   resize         photos: made smaller (about 2048 px) at the sender.
--   *_by, *_at     who accepted, declined or cancelled it, and when: a
--                  person's name or 'admin' or the friend's house.
--   expires_at     an offer nobody answers, or an accepted share that makes
--                  no progress, expires 14 days after its last progress.
--   seen_at        in: when someone here saw that it arrived (the
--                  "arrived" event and the unread count stop then).
--
-- friend_share_items: one row per photo or file, by index.
--   photo_id       photos: 16 bytes, HMAC of the house secret, the friend,
--                  the original's hash and the resize flag (never the hash).
--   name           files: the cleaned name; photos: the date-based name.
--   state          pending, have (dedupe: the receiver holds it already),
--                  done, refused, held (an adult hasn't checked it yet).
--   library_id, rel_path, media_item_id   where it landed (in) or what it
--                  was made from (out).
--   staged         out: the prepared file's name in the outbox staging
--                  folder (deleted when the share ends).
--
-- friend_share_have: the receiver's have-list, one bitmap per item (one bit
--   per 1 MiB chunk), so a resume moves only the missing chunks.
--
-- friend_share_envelopes: KIND_SHARE offers and replies waiting to go over
--   Tor (they ride the same delivery as messages and list changes).
--
-- friend_share_senders: the people at a friend house that this house
--   allows to send it photos and files (an admin allows each one, the first
--   time: owner question 16). The handle is derived by the friend's house
--   from its person id with its own secret: stable across renames,
--   meaningless outside that pair of houses.
--
-- friend_share_rules: per friend: auto-accept files up to N GB (NULL: off),
--   "Ask before each new batch of photos in a followed album", and the
--   standing "From <friend>" album one-off photos land in.
--
-- friend_share_notice: who has seen and ticked "You are responsible for
--   what you send" (section 3.6), once per person.
--
-- IF NOT EXISTS throughout. No semicolon or double dash inside a
-- statement: the test kits split this file naively.

CREATE TABLE IF NOT EXISTS friend_shares (
    id               BYTEA PRIMARY KEY CHECK (octet_length(id) = 16),
    direction        TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    purpose          TEXT NOT NULL CHECK (purpose IN ('photos', 'files')),
    friend_id        TEXT REFERENCES friend_houses_friends (id) ON DELETE SET NULL,
    house_key        BYTEA NOT NULL CHECK (octet_length(house_key) = 32),
    friend_name      TEXT NOT NULL CHECK (length(friend_name) BETWEEN 1 AND 60),
    space_id         BYTEA CHECK (space_id IS NULL OR octet_length(space_id) = 16),
    person_id        INT REFERENCES people (id) ON DELETE SET NULL,
    person_name      TEXT CHECK (person_name IS NULL OR length(person_name) <= 60),
    sender_handle    BYTEA CHECK (sender_handle IS NULL OR octet_length(sender_handle) = 16),
    sender_name      TEXT CHECK (sender_name IS NULL OR length(sender_name) <= 60),
    state            TEXT NOT NULL CHECK (state IN ('offered', 'waiting', 'checking', 'accepted', 'moving',
                                                    'paused', 'done', 'declined', 'cancelled', 'expired',
                                                    'failed')),
    reason           TEXT CHECK (reason IS NULL OR reason ~ '^[a-z_]{1,32}$'),
    item_count       INT NOT NULL CHECK (item_count BETWEEN 0 AND 500),
    total_bytes      BIGINT NOT NULL DEFAULT 0 CHECK (total_bytes >= 0),
    bytes_done       BIGINT NOT NULL DEFAULT 0 CHECK (bytes_done >= 0),
    hashlist_sha256  BYTEA CHECK (hashlist_sha256 IS NULL OR octet_length(hashlist_sha256) = 32),
    offer            BYTEA,
    note             TEXT CHECK (note IS NULL OR length(note) <= 200),
    resize           BOOLEAN NOT NULL DEFAULT TRUE,
    album_name       TEXT CHECK (album_name IS NULL OR length(album_name) <= 80),
    local_album_id   BIGINT REFERENCES photo_albums (id) ON DELETE SET NULL,
    left_out         INT NOT NULL DEFAULT 0 CHECK (left_out >= 0),
    accepted_by      TEXT,
    accepted_at      TIMESTAMPTZ,
    declined_by      TEXT,
    declined_at      TIMESTAMPTZ,
    cancelled_by     TEXT,
    cancelled_at     TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at      TIMESTAMPTZ,
    expires_at       TIMESTAMPTZ NOT NULL DEFAULT (now() + interval '14 days'),
    seen_at          TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS friend_shares_friend_idx ON friend_shares (friend_id, created_at DESC);
CREATE INDEX IF NOT EXISTS friend_shares_house_idx ON friend_shares (house_key, created_at DESC);
CREATE INDEX IF NOT EXISTS friend_shares_live_idx ON friend_shares (state)
    WHERE state IN ('offered', 'waiting', 'checking', 'accepted', 'moving', 'paused');

CREATE TABLE IF NOT EXISTS friend_share_items (
    share_id       BYTEA NOT NULL REFERENCES friend_shares (id) ON DELETE CASCADE,
    idx            INT NOT NULL CHECK (idx BETWEEN 0 AND 499),
    name           TEXT NOT NULL CHECK (octet_length(name) BETWEEN 1 AND 100),
    type           TEXT NOT NULL CHECK (type ~ '^[a-z0-9.+-]{1,40}/[a-z0-9.+-]{1,60}$'),
    size_bytes     BIGINT NOT NULL CHECK (size_bytes >= 0),
    photo_id       BYTEA CHECK (photo_id IS NULL OR octet_length(photo_id) = 16),
    taken_at       TIMESTAMPTZ,
    sha256         BYTEA CHECK (sha256 IS NULL OR octet_length(sha256) = 32),
    flag           TEXT NOT NULL DEFAULT 'none' CHECK (flag IN ('none', 'program', 'locked', 'nested')),
    state          TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'have', 'done', 'refused', 'held')),
    library_id     TEXT,
    rel_path       TEXT,
    media_item_id  BIGINT REFERENCES media_items (id) ON DELETE SET NULL,
    staged         TEXT CHECK (staged IS NULL OR staged ~ '^[0-9a-f]{32}-[0-9]{1,3}\.(jpg|png)$'),
    PRIMARY KEY (share_id, idx)
);

CREATE INDEX IF NOT EXISTS friend_share_items_photo_idx ON friend_share_items (photo_id)
    WHERE photo_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS friend_share_items_media_idx ON friend_share_items (media_item_id)
    WHERE media_item_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS friend_share_have (
    share_id  BYTEA NOT NULL,
    idx       INT NOT NULL,
    bitmap    BYTEA NOT NULL CHECK (octet_length(bitmap) <= 13000),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (share_id, idx),
    FOREIGN KEY (share_id, idx) REFERENCES friend_share_items (share_id, idx) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS friend_share_envelopes (
    id          BIGSERIAL PRIMARY KEY,
    share_id    BYTEA NOT NULL REFERENCES friend_shares (id) ON DELETE CASCADE,
    house_key   BYTEA NOT NULL CHECK (octet_length(house_key) = 32),
    msg_id      BYTEA NOT NULL UNIQUE CHECK (octet_length(msg_id) = 16),
    envelope    BYTEA NOT NULL,
    state       TEXT NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'sent')),
    attempts    INT NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at     TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS friend_share_envelopes_queued_idx ON friend_share_envelopes (house_key, id)
    WHERE state = 'queued';

CREATE TABLE IF NOT EXISTS friend_share_senders (
    friend_id   TEXT NOT NULL REFERENCES friend_houses_friends (id) ON DELETE CASCADE,
    handle      BYTEA NOT NULL CHECK (octet_length(handle) = 16),
    last_name   TEXT NOT NULL CHECK (length(last_name) BETWEEN 1 AND 60),
    allowed_by  TEXT NOT NULL,
    allowed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (friend_id, handle)
);

CREATE TABLE IF NOT EXISTS friend_share_rules (
    friend_id         TEXT PRIMARY KEY REFERENCES friend_houses_friends (id) ON DELETE CASCADE,
    auto_accept_gb    INT CHECK (auto_accept_gb IS NULL OR auto_accept_gb BETWEEN 1 AND 10000),
    ask_each_batch    BOOLEAN NOT NULL DEFAULT FALSE,
    oneoff_album_id   BIGINT REFERENCES photo_albums (id) ON DELETE SET NULL,
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS friend_share_notice (
    person_id    INT PRIMARY KEY REFERENCES people (id) ON DELETE CASCADE,
    accepted_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
