-- V106 — one house's Docker names (1.6.0, SDK 1.27; domovoi/docker_names.py,
-- docs/PLUGIN_DEVELOPMENT.md "Docker names").
--
-- Two Domovoi houses on one machine (a second core for testing, the Windows
-- installer's distro next to a dev core) must not fight over Docker names.
--
-- house_identity: the house's instance id, a uuid4 made once on the first
-- boot that finds no row and never changed after. Its first 8 hex digits are
-- the house's suffix: a container, volume, compose project or network the
-- house makes is called <base>-<suffix> and labelled
-- org.domovoi.house=<suffix>. One row only (id = 1). A restored backup brings
-- the row back with it: the same house, the same names.
--
-- docker_adoptions: what an owner ("core", or "plugin:<slug>") decided about
-- the bare-named objects an older Domovoi left behind, one row per group
-- (Friend Houses' containers; a plugin's container + compose project +
-- volumes). adopted = true: those bases keep their bare names for good, and
-- the house treats them as its own (Docker can't add a label to an existing
-- container or volume, so this row is what makes them ours). adopted =
-- false: the bare names are not this house's; it uses suffixed names.
-- Written once per (owner, grp) and never changed; a plugin's rows go when it
-- is uninstalled with its data purged.

CREATE TABLE IF NOT EXISTS house_identity (
    id          SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    instance_id UUID NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS docker_adoptions (
    owner      TEXT NOT NULL CHECK (owner = 'core' OR owner LIKE 'plugin:%'),
    grp        TEXT NOT NULL CHECK (length(grp) BETWEEN 1 AND 128),
    adopted    BOOLEAN NOT NULL,
    bases      TEXT[] NOT NULL,
    decided_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner, grp)
);
