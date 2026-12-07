-- V107 — a room player's data volume, when it isn't the one its name gives
-- (1.6.0; domovoi/docker_names.py settle_room_players, mpd_provisioner).
--
-- A room's volume is normally derived from its player's name
-- (domovoi-mpd-<room>-data[-<suffix>]). When this house takes a new Docker
-- identity (`python -m domovoi.docker_names new-identity`), its own players
-- are made again under the new suffix, but a volume can't be renamed: the
-- room keeps its old volume (its queue, playlists, database), and this
-- column records it. NULL: the derived name, as before.

ALTER TABLE mpd_rooms ADD COLUMN IF NOT EXISTS volume_name TEXT;
