-- V122 — where the original of a house found to be a copy is (1.6.0).
--
-- V121 marks a house the core proved to be a copy of another Domovoi on this
-- machine (house_identity.found_copy_at). A house MOVED by copying its data
-- folder, the old folder left in place at its first start, looks exactly
-- like a copy, so the admin's "This is the house now" (Settings -> System)
-- clears the mark once the other folder is gone. These two say what to look
-- for, written when the mark is (the first sighting wins):
--
--   found_copy_from  the other data folder (or, when Friend Houses' check
--                    found it, the other house's folder it saw mounted)
--   found_copy_iid   the identity this house had before it took its own:
--                    the original's, still in that folder's identity file
--                    while the original is there
--
-- NULL: unknown (a mark from before this migration).

ALTER TABLE house_identity ADD COLUMN IF NOT EXISTS found_copy_from TEXT;
ALTER TABLE house_identity ADD COLUMN IF NOT EXISTS found_copy_iid TEXT;
