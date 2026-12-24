"""How many friends a house keeps, and how many it watches.

``CLOSE_MAX``: the close friends. Only they get the 10-minute presence
check and the start-up "I'm back"; every other friend is connected to only
when something is sent. 8 is a constant so a later release can change it
without a migration.

``DEFAULT_MAX_FRIENDS``: the most friends a house takes on (active friends,
plus the requests this house sent and the friend files it handed out that
can still become friends) until an admin chooses otherwise. Friend Houses is
for friends and family, not a contact list, so it is 42 (owner, 2026-12-24).
An admin may choose any number from ``CLOSE_MAX`` (never below what the
house already has); there is no policy ceiling, only warnings: one above
``SHARD_SIZE`` (more than one hidden address), and a second, separate one
above ``SECOND_WARNING_ABOVE``, the old limit of 150.
``HARD_MAX_FRIENDS`` is not a policy: it is where the code runs out of
addresses (below).

What holds for every total is the PER-ADDRESS size: ``SHARD_SIZE`` friends
on one hidden address, whatever the household chose, because Tor puts every
authorized client of the friends' onion service into the onion's descriptor,
and the descriptor has a size cap. MEASURED on the real Tor network (tor 0.4.9.15, Testing, 2026-12-12):
368 authorized clients fit with Tor's default 3 introduction points; at 369
Tor refuses to publish ("We just made an HS descriptor that's too big") and
NO friend can reach the house. The size grows in steps (the client list is
padded in 10,000-byte blocks): N 1-64 encode to 14,014 bytes, 128-200 to
27,554, 250-368 to 41,094, against a 50,000-byte cap. 64 leaves wide margin.
More introduction points lower the ceiling (at 20, only about 112-128 fit), so
the friends' onion must keep the default: a test pins that in
``tor_config.render_torrc``.

How many addresses a house can have: at most 1,000 (``tor_config.SHARD_MAX``
999 and ``hs-main``; the listener serves as many sockets), so 64,000 places.
One address is kept spare for friend requests waiting for an answer. Long
before that, start-up time, the memory of the Tor container (256 MB) and the
descriptors to publish for each address are what would give out first.

What has been measured near 150, and no more: 150 client keys on ONE address
published and connected on real Tor, where a reload stalled a connected
client for over 100 seconds (why an address holds 64), and 368 is that
address's descriptor ceiling. No house with anywhere near 150 friends has
been run, and three addresses of 64 never have.
"""

import logging
import os

CLOSE_MAX = 8
# What a household gets until an admin chooses otherwise.
DEFAULT_MAX_FRIENDS = 42
# The limit before 42. Above it, a second warning. NOT a tested size: no house
# that large has been run.
SECOND_WARNING_ABOVE = 150
# Friends per hidden address ("shard"; FRIEND-SHARDS design note). Counts the
# active friends on a shard plus the requests and friend files that reserve
# a place on it. A multiple of Tor's padding of 16 and far under the 368 a
# descriptor holds (measured); a second address is made only when every one
# is full. A test keeps both limits well under that cliff.
SHARD_SIZE_DEFAULT = 64
# The most addresses the code can make (tor_config.SHARD_MAX + 1), and so the
# most friends: one address is kept spare for requests waiting for an answer.
ADDRESSES_MAX = 1000
HARD_MAX_FRIENDS = (ADDRESSES_MAX - 1) * SHARD_SIZE_DEFAULT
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

# For throwaway test houses only (the real-Tor move run): hold back a ready
# move's TELLING by this many seconds, so a friend's own call on the old
# address can be watched being answered with the new one. The listener's
# answer is never held. 0..3600 seconds; anything else is ignored.
MOVE_TELL_DELAY_ENV = "DOMOVOI_FH_MOVE_TELL_DELAY_FOR_TESTS"
MOVE_TELL_DELAY_MAX = 3600.0


def _tell_delay(raw: str | None) -> float:
    if raw is None:
        return 0.0
    try:
        value = float(raw.strip())
    except ValueError:
        return 0.0
    return value if 0.0 <= value <= MOVE_TELL_DELAY_MAX else 0.0  # NaN fails the range test too


MOVE_TELL_DELAY_SEC = _tell_delay(os.environ.get(MOVE_TELL_DELAY_ENV))


def warn_if_test_tell_delay(raw: str | None = None, *, delay: float | None = None) -> bool:
    """A WARNING when the test-only delay is in force: a live house would
    leave a moved friend on the old address's statement for that long."""
    raw = os.environ.get(MOVE_TELL_DELAY_ENV) if raw is None else raw
    delay = MOVE_TELL_DELAY_SEC if delay is None else delay
    if raw is None or delay <= 0:
        return False
    logging.getLogger(__name__).warning(
        "Friend Houses: %s is set (%g s). It is only for test houses: a friend being moved to another "
        "hidden address is told its new address that much later. Unset it on a house that is in use.",
        MOVE_TELL_DELAY_ENV, delay)
    return True


warn_if_test_tell_delay()

CLOSE_FULL_WORDS = f"You can have up to {CLOSE_MAX} close friends. Remove one first."
# The other house's limit is its own and isn't sent over the wire.
OTHER_HOUSE_FULL_WORDS = "That house has reached its limit of friends."


def friends_full_words(most: int) -> str:
    """What the admin reads when this house is at its limit of ``most``. The
    phone apps show it too, where "Settings" alone would mean the phone's: it
    names the dashboard. One line under 300 characters, or they use their own."""
    if most >= HARD_MAX_FRIENDS:
        return (f"This house has reached {most} friends, the most Domovoi can hold. "
                "Remove a friend to add another.")
    return (f"This house has reached {most} friends, its limit. "
            "Remove a friend to add another, or an admin can raise the limit on the dashboard, "
            "under Settings → Household → Friend Houses.")


def too_many_words() -> str:
    """Why a number above :data:`HARD_MAX_FRIENDS` is refused."""
    return (f"Domovoi can make at most {ADDRESSES_MAX:,} hidden addresses of {SHARD_SIZE_DEFAULT} friends each, "
            f"so choose {HARD_MAX_FRIENDS:,} or fewer.")


def many_friends_words() -> str:
    """The warning before an admin raises the limit past one hidden address."""
    return (f"With more than {SHARD_SIZE} friends this house uses more than one hidden address for them, "
            "so starting up and reaching friends can take longer. This hasn't been tried with a full house. "
            "Friend Houses is meant for friends and family.")


# The second warning, above SECOND_WARNING_ABOVE. ``{friends}`` and
# ``{addresses}`` are filled in (the page does it for the number being typed).
UNTESTED_WARNING = (
    f"{{friends}} friends is more than the {SECOND_WARNING_ABOVE} Domovoi was built around, and no house "
    "anywhere near that size has been run.",
    "This house would need about {addresses} hidden addresses to publish and keep up, so starting up can be "
    "slower and may fail.",
    "After changes, friends may be unable to reach this house for minutes at a time.",
    "The Tor helper could run out of memory, which would cut off every friend, and it puts more load on this "
    "computer and on the Tor network.",
    f"An address holding too many friends would stop answering all of them, so Domovoi keeps every address "
    f"to {SHARD_SIZE_DEFAULT} friends whatever the total.",
    "It's your hardware and your choice; Domovoi can't promise it works.",
)
UNTESTED_ACK_WORDS = "I understand no house this large has been run and it may not work."


def addresses_for(friends: int) -> int:
    return -(-max(0, friends) // SHARD_SIZE)


def untested_words(friends: int) -> str:
    return " ".join(UNTESTED_WARNING).format(friends=friends, addresses=addresses_for(friends))
