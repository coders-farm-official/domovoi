"""How many friends a house keeps, and how many it watches.

``CLOSE_MAX``: the close friends. Only they get the 10-minute presence
check and the start-up "I'm back"; every other friend is connected to only
when something is sent. 8 is a constant so a later release can change it
without a migration.

``MAX_FRIENDS``: the most friends a house takes on (active friends, plus
the requests this house sent and the friend files it handed out that can
still become friends). Tor puts every authorized client of the friends'
onion service into the onion's descriptor, and the descriptor has a size
cap. MEASURED on the real Tor network (tor 0.4.9.15, Testing, 2026-12-12):
368 authorized clients fit with Tor's default 3 introduction points; at 369
Tor refuses to publish ("We just made an HS descriptor that's too big") and
NO friend can reach the house. The size grows in steps (the client list is
padded in 10,000-byte blocks): N 1-64 encode to 14,014 bytes, 128-200 to
27,554, 250-368 to 41,094, against a 50,000-byte cap. 150 leaves margin. More introduction points lower the
ceiling (at 20, only about 112-128 fit), so the friends' onion must keep
the default: a test pins that in ``tor_config.render_torrc``.
"""

import logging
import os

CLOSE_MAX = 8
MAX_FRIENDS = 150
# Friends per hidden address ("shard"; FRIEND-SHARDS design note). Counts the
# active friends on a shard plus the requests and friend files that reserve
# a place on it. A multiple of Tor's padding of 16 and far under the 368 a
# descriptor holds (measured); a second address is made only when every one
# is full. A test keeps both limits well under that cliff.
SHARD_SIZE_DEFAULT = 64
# For throwaway test houses only (the real-Tor sharding run): the
# environment variable can LOWER the size, never raise it, so a test house
# makes its second address after one or two friends. Anything else is
# ignored.
SHARD_SIZE_ENV = "DOMOVOI_FH_SHARD_SIZE_FOR_TESTS"


def _shard_size(raw: str | None) -> int:
    if raw is not None and raw.strip().isdigit() and 1 <= int(raw.strip()) <= SHARD_SIZE_DEFAULT:
        return int(raw.strip())
    return SHARD_SIZE_DEFAULT


SHARD_SIZE = _shard_size(os.environ.get(SHARD_SIZE_ENV))


def warn_if_test_size(raw: str | None = None, *, size: int | None = None) -> bool:
    """A WARNING when the test-only shard size is in force: on a live house it
    would move nearly every friend to other addresses. True when it warned."""
    raw = os.environ.get(SHARD_SIZE_ENV) if raw is None else raw
    if raw is None or (SHARD_SIZE if size is None else size) >= SHARD_SIZE_DEFAULT:
        return False
    logging.getLogger(__name__).warning(
        "Friend Houses: %s is set (friends per address: %d). It is only for test houses: it moves friends "
        "to other hidden addresses. Unset it on a house that is in use.", SHARD_SIZE_ENV,
        SHARD_SIZE if size is None else size)
    return True


warn_if_test_size()

CLOSE_FULL_WORDS = f"You can have up to {CLOSE_MAX} close friends. Remove one first."
FRIENDS_FULL_WORDS = (f"This house has reached {MAX_FRIENDS} friends, the most Domovoi supports. "
                      "Remove a friend to add another.")
OTHER_HOUSE_FULL_WORDS = "That house has reached the most friends Domovoi supports."
