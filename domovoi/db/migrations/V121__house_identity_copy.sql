-- V121 — a house found to be a copy never adopts bare Docker names
-- (1.6.0; R8-DOCKER-1 follow-on, Security 2026-12-12).
--
-- house_identity.found_copy_at: when the core proved this house is a copy of
-- another Domovoi on this machine (docker_names.load, check_copy,
-- check_home_copy) and took a new identity. From then on every plugin's
-- adopt_legacy(..., ours=True) is recorded as declined: the bare-named
-- containers and volumes the backup's settings point at are the ORIGINAL's.
-- It outlives the boot that found it (a plugin installed later is declined
-- too). NULL: never found to be a copy. The `new-identity` command run by
-- hand neither sets nor clears it (it may be run on the original).

ALTER TABLE house_identity ADD COLUMN IF NOT EXISTS found_copy_at TIMESTAMPTZ;
