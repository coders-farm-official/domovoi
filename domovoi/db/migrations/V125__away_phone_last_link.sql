-- Away chat: what each phone's last completed connection was.
--
-- away_phones.last_link_at: when the listener last completed an away
-- connection (a Noise handshake) for this phone, with its current keys.
-- away_phones.last_link_dac2: whether that connection was DAC2 (hybrid) or
-- DAC1. NULL means no connection since the phone enrolled; enrolling again
-- (new keys) clears both. System -> Chat from away reads them to say which
-- phones need an app update for future-proof protection.

ALTER TABLE away_phones ADD COLUMN IF NOT EXISTS last_link_at TIMESTAMPTZ;
ALTER TABLE away_phones ADD COLUMN IF NOT EXISTS last_link_dac2 BOOLEAN;
