-- V127 — announcements held for a call (domovoi/held_announcements.py).
--
-- One row per line held, so a restart or a dropped line can be told to
-- whoever sent it, and a routine's run record can be updated. **No words**:
-- the announcement's text is never written. ref is random (the dashboard
-- and apps ask what became of the lines they hold a ref for). source is
-- dashboard, voice (ask_room is where it was said from), chat (thread_id)
-- or routine (routine_run_id, routine_step). outcome NULL means still
-- waiting. Rows are pruned after 24 hours.
--
-- IF NOT EXISTS throughout. No semicolon or double dash inside a
-- statement: the test kits split this file naively.
CREATE TABLE IF NOT EXISTS held_announcements (
    ref             TEXT        PRIMARY KEY,
    room_id         TEXT        NOT NULL,
    source          TEXT        NOT NULL CHECK (source IN ('dashboard', 'voice', 'chat', 'routine')),
    ask_room        TEXT,
    thread_id       BIGINT,
    routine_run_id  BIGINT,
    routine_step    INT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at      TIMESTAMPTZ NOT NULL,
    outcome         TEXT        CHECK (outcome IN ('said', 'dropped')),
    reason          TEXT,
    ended_at        TIMESTAMPTZ,
    told_at         TIMESTAMPTZ
);
