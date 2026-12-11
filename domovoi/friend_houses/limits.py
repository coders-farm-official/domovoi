"""How many friends a house keeps, and how many it watches.

``CLOSE_MAX``: the close friends. Only they get the 10-minute presence
check and the start-up "I'm back"; every other friend is connected to only
when something is sent. 8 is a constant so a later release can change it
without a migration.

``MAX_FRIENDS``: the most friends a house takes on (active friends, plus
the requests this house sent and the friend files it handed out that can
still become friends). Tor puts every authorized client of the friends'
onion service into the onion's descriptor, and the descriptor has a size
cap. By rend-spec-v3 arithmetic about 350 clients fit with Tor's default 3
introduction points (auth-client lines, padded to 16 clients, the first
layer padded to 10k); 150 leaves margin. More introduction points lower the
ceiling (at 20, only about 112-128 fit), so the friends' onion must keep
the default: a test pins that in ``tor_config.render_torrc``.
"""

CLOSE_MAX = 8
MAX_FRIENDS = 150
# Friends per hidden address ("shard"; FRIEND-SHARDS design note). Counts the
# active friends on a shard plus the requests and friend files that reserve
# a place on it. A multiple of Tor's padding of 16 and far under the ~350 a
# descriptor holds; a second address is made only when every one is full.
SHARD_SIZE = 64

CLOSE_FULL_WORDS = f"You can have up to {CLOSE_MAX} close friends. Remove one first."
FRIENDS_FULL_WORDS = (f"This house has reached {MAX_FRIENDS} friends, the most Domovoi supports. "
                      "Remove a friend to add another.")
OTHER_HOUSE_FULL_WORDS = "That house has reached the most friends Domovoi supports."
