-- V126 — keep no time of a phone's last away connection (1.6.0; Security
-- R8F-AWAYLINK-1).
--
-- V125 added away_phones.last_link_at (when a phone last connected away)
-- beside last_link_dac2. Nothing reads the time: it was only a record of when
-- a person's phone was last used away from home, in the database and its
-- backups. The house keeps only last_link_dac2 (whether that phone's last
-- away connection used the future-proof handshake), which the Chat from away
-- page shows.

ALTER TABLE away_phones DROP COLUMN IF EXISTS last_link_at;
