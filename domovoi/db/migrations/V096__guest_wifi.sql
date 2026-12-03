-- V096 — the guest Wi-Fi card (1.6.0, plan item 7).
--
-- guest_wifi: one row at most (id = 1). An admin sets the network's name,
-- its security (WPA covers WPA/WPA2/WPA3 personal, as the WIFI: QR code
-- says it; nopass is an open network) and its password in Settings →
-- Household → Guest Wi-Fi. The password is never stored as text:
-- password_sealed is AES-256-GCM sealed with the key in
-- ~/.domovoi/secret-box.key (domovoi/secret_box.py), so a dump of this
-- database alone doesn't hold it. NULL for an open network.
--
-- guest_wifi_screens: the screens an admin chose "Show on this screen" on
-- (a hallway tablet, a guest's browser). Each holds a random key in its own
-- browser storage; only the key's sha256 is kept here. Revoked by deleting
-- the row.
--
-- IF NOT EXISTS, so a lane patched by hand takes it again cleanly. No
-- semicolon or double dash inside a statement: the test kits split this
-- file naively.

CREATE TABLE IF NOT EXISTS guest_wifi (
    id              SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    ssid            TEXT NOT NULL,
    security        TEXT NOT NULL DEFAULT 'WPA' CHECK (security IN ('WPA', 'WPA2', 'WPA3', 'nopass')),
    hidden          BOOLEAN NOT NULL DEFAULT FALSE,
    password_sealed BYTEA,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS guest_wifi_screens (
    id          BIGSERIAL PRIMARY KEY,
    key_hash    TEXT NOT NULL UNIQUE,
    label       TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at TIMESTAMPTZ
);
