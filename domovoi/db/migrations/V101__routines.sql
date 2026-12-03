-- V101 — Routines (1.6.0): a named list of things the house already knows
-- how to do ("Goodnight": stop the music everywhere, set the bedroom to 20
-- percent, say "Sleep well"), started by voice or typed chat, a button, or
-- a schedule (domovoi/routines/).
--
-- No routine is shipped (owner, 2026-12-02): the table starts empty.
--
-- routines
--   name         what the household calls it ("Goodnight"), as typed.
--   name_key     the name as it is compared (lower case, spaces squeezed):
--                two routines can't share a name.
--   enabled      off: no schedule, no voice phrase, no button runs it.
--   definition   everything else, validated by domovoi/routines/model.py
--                before it is written: the extra phrases that start it,
--                its room, its schedules, its if-conditions and its steps.
--   next_run_at  the next scheduled time, worked out from the schedules on
--                the household's wall clock. The scheduler moves it forward
--                in the same statement that claims a run, so a time is run
--                at most once, across a restart or a second core.
--   last_*       the last run, for the list: when, how it went, and a
--                plain sentence when something didn't work.
--
-- routine_runs: the run log, the newest 20 per routine (older rows go when
-- a new one is written). ``steps`` holds each step's outcome as plain
-- words; no transcripts, no person.
CREATE TABLE IF NOT EXISTS routines (
    id           BIGSERIAL PRIMARY KEY,
    name         TEXT NOT NULL,
    name_key     TEXT NOT NULL,
    enabled      BOOLEAN NOT NULL DEFAULT TRUE,
    definition   JSONB NOT NULL DEFAULT '{}'::jsonb,
    next_run_at  TIMESTAMPTZ,
    last_run_at  TIMESTAMPTZ,
    last_result  TEXT,
    last_detail  TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT routines_name_key_uniq UNIQUE (name_key),
    CONSTRAINT routines_last_result_chk
        CHECK (last_result IS NULL OR last_result IN ('ok', 'partial', 'failed', 'skipped', 'missed'))
);

CREATE INDEX IF NOT EXISTS routines_next_run_idx
    ON routines (next_run_at) WHERE enabled AND next_run_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS routine_runs (
    id             BIGSERIAL PRIMARY KEY,
    routine_id     BIGINT NOT NULL REFERENCES routines(id) ON DELETE CASCADE,
    trigger_kind   TEXT NOT NULL,
    room_id        TEXT,
    scheduled_for  TIMESTAMPTZ,
    started_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at    TIMESTAMPTZ,
    result         TEXT NOT NULL,
    detail         TEXT,
    steps          JSONB NOT NULL DEFAULT '[]'::jsonb,
    CONSTRAINT routine_runs_result_chk
        CHECK (result IN ('ok', 'partial', 'failed', 'skipped', 'missed'))
);

CREATE INDEX IF NOT EXISTS routine_runs_routine_idx
    ON routine_runs (routine_id, started_at DESC, id DESC);
