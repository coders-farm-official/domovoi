-- V091 — The version of a plugin whose code has run on this house (1.5.0,
-- SDK 1.22 uninstall hook).
--
-- Uninstalling a DISABLED plugin that declares an uninstall hook loads its
-- code once, in cleanup-only mode, to run that hook. That must never be
-- the first time the plugin's code runs: a plugin installed or upgraded
-- while disabled, whose code never loaded, would otherwise run for the
-- first time at an uninstall, with nobody having seen it work.
--
--   ran_version  the plugin version whose code last loaded successfully
--                (imported, register() ran, contract checks passed) in the
--                core; written by the loader at every successful load.
--                NULL: no version of it has loaded since this column
--                exists. The cleanup-only load runs only when it equals
--                the row's version.
--
-- Rows loaded now (enabled, ok or degraded) have run the code they hold;
-- anything else is unknown and stays NULL until its next load.

ALTER TABLE plugins ADD COLUMN ran_version TEXT;

UPDATE plugins
   SET ran_version = version
 WHERE enabled AND status IN ('ok', 'degraded');
