-- V128 — Friend Houses: the household's limit of friends.
--
-- The limit is max_friends in the household_settings row 'friend_houses'
-- (domovoi/friend_houses/store.py, friend_max). No value means the default
-- of 42. A house that already has more than 42 (friends, requests it sent
-- and unused friend files, the number the limit counts) gets exactly that
-- number, so nobody is dropped and nothing about its hidden
-- addresses changes. A value already chosen is never overwritten.
--
-- No semicolon or double dash inside the statement: the test kits split this
-- file naively.

INSERT INTO household_settings (key, value)
SELECT 'friend_houses', jsonb_build_object('max_friends', c.n)
    FROM (
        SELECT (SELECT count(*) FROM friend_houses_friends WHERE state = 'active')
             + (SELECT count(*) FROM friend_houses_requests
                WHERE direction = 'out' AND state IN ('unsent', 'sent') AND expires_at > now())
             + (SELECT count(*) FROM friend_houses_invites
                WHERE used_at IS NULL AND cancelled_at IS NULL AND expires_at > now()) AS n
    ) c
    WHERE c.n > 42
ON CONFLICT (key) DO UPDATE SET value = household_settings.value || EXCLUDED.value, updated_at = now()
    WHERE NOT jsonb_exists(household_settings.value, 'max_friends');
