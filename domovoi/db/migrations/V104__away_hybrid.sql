-- V104 — hybrid (X25519 + ML-KEM-768) away chat (1.6.0, design note
-- PQ-HYBRID 5.3; docs/FRIEND_HOUSES_WIRE.md, "Away chat: DAC2").
--
-- away_phones.pq_since: when this phone, with its current Noise key, first
-- completed a DAC2 handshake (or said, inside a DAC1 hello, an app version
-- that speaks DAC2). From then on a DAC1 handshake from that key is
-- refused. Enrolling again (new keys, on the home network) clears it.

ALTER TABLE away_phones ADD COLUMN IF NOT EXISTS pq_since TIMESTAMPTZ;
