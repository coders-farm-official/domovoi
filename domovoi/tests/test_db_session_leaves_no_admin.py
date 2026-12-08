"""A ``db_session`` test that claims the house leaves no admin behind (#160).

The tests that set an admin password on the real database (test_calls'
and test_kids_room's web-route tests, test_house_facts' recordings test)
counted on the NEXT ``db_session`` emptying ``admin_auth`` at its start.
A test that takes no ``db_session`` got the admin instead: no pre-setup
grace, so ``/api/devices/register`` answered 401 and every chat test that
registers its own device (chat_devices.DeviceTestClient) failed at once,
"X-Device-Token or admin session required", on whichever xdist worker ran
one of those tests last before them. ``db_session`` now puts the house
back to pre-setup when it is torn down (conftest._back_to_pre_setup).

The two tests run in this order, on one worker (the xdist group): the
first claims the house the way test_calls does, the second is a chat-side
caller with no ``db_session`` of its own.
"""

from __future__ import annotations

import pytest

from domovoi import admin_auth
from domovoi.tests.chat_devices import DeviceTestClient
from domovoi.tests.conftest import requires_db
from web.backend.db import session_scope

pytestmark = [requires_db, pytest.mark.xdist_group("db-session-leaves-no-admin")]


async def test_a_db_session_test_claims_the_house(db_session) -> None:
    async with session_scope() as s:
        await admin_auth.set_password(s, "correct-horse-battery")
        await admin_auth.ensure_device_token_row(s)
    async with session_scope() as s:
        assert await admin_auth.has_admin_auth(s)


def test_the_next_test_without_a_db_session_is_back_in_pre_setup() -> None:
    from web.backend.main import app

    # The register call is the one every chat test's device client makes
    # first; it needs the pre-setup grace (no household token here).
    with DeviceTestClient(app) as c:
        assert c.device_id
