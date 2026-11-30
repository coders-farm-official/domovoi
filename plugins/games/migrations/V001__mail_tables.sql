-- Games hub V001: tables played by mail (over days), kept across restarts.
-- Runs with search_path = plugin_games, public. No references to core tables.

-- Tables this house hosts. ``data`` is the table as the hub saves it: the
-- game, its seats (each player's id, display name and colour, kept only
-- while the table exists), options, the deal's seed and the log of every
-- change since, replayed to rebuild the game after a restart.
CREATE TABLE mail_tables (
    code        TEXT PRIMARY KEY,
    data        JSONB NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Our players' seats at friend houses' tables: the host's last room and
-- each of our players' last view (what their house showed them), our share
-- of the deal's seed until the game ends.
CREATE TABLE guest_tables (
    house       TEXT NOT NULL,          -- this plugin's id for the friend house
    code        TEXT NOT NULL,
    data        JSONB NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (house, code)
);
