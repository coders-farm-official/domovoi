# Friend Houses and away chat: hybrid handshakes (wire reference)

Since 1.6.0, Friend Houses (house to house) and away chat (phone to its own house) mix a
post-quantum key exchange, **ML-KEM-768** (FIPS 203), into every connection between upgraded
houses and apps, on top of the X25519 Noise handshake they already use. A recording of such a
connection stays private even if X25519 is broken one day by a large quantum computer. People see
this as **"Future-proof"** on a friend's card; this page is the byte-level contract every
implementation follows (the core and its listener in Python, the phones' Rust library
`native/domovoi-tor`, and the Kotlin and Swift code around it).

The shared test vectors are `domovoi/tests/vectors/pq_hybrid.json` (made by
`scripts/dev/gen_pq_vectors.py`; its `about` section documents each section's shape). Every
implementation runs the sections it can.

What it does **not** cover is in [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md), "Future-proof
connections": Tor itself, the handshake payloads (who talked), metadata, and anything sent before
both sides updated.

## The primitives

| | |
|---|---|
| Classical | Noise `IK_25519_ChaChaPoly_SHA256` (pairing: `IKpsk2`), unchanged |
| Post-quantum | ML-KEM-768, FIPS 203 final (not Kyber round 3): ek 1,184 B, ct 1,088 B, ss 32 B |
| Combiner | HKDF-SHA256 (RFC 5869) |
| Rekey | Noise `Rekey()`: `k = ENCRYPT(k, nonce 2^64-1, ad "", 32 zero bytes)[0:32]`, nonce counter carries on |

The caller makes a **fresh ML-KEM-768 key pair for each connection** and throws it away after the
handshake. The answerer checks the caller's static key against its friend list (or enrolled
phones) first, then **validates `ek`** with FIPS 203's encapsulation-key check (section 7.2: every
12-bit coefficient below q = 3329, exact length); a key that fails closes the connection without
a word. Only then does it encapsulate.

## The combiner

At the end of the Noise handshake (after message 2) both sides hold the final chaining key `ck`
(32 bytes) and the handshake hash `h`. Instead of Noise's `Split()`:

```
ikm   = ss_kem || ck                                       64 bytes
salt  = h
info  = "domovoi-pq-hybrid-v1" || label || SHA-256(ek) || SHA-256(ct)
        label = "fh-session" | "fh-pairing" | "away"       (ASCII, no length prefix)
okm   = HKDF-SHA256(salt, ikm, info, 64)
k_i2r = okm[0:32]          the caller's sending key (answerer's receiving key)
k_r2i = okm[32:64]         the answerer's sending key
h_pq  = SHA-256(h || "domovoi-pq-hybrid-v1" || SHA-256(ek) || SHA-256(ct))
```

Both directions start with nonce 0. `h_pq` replaces `h` wherever a later step reads the
handshake hash (the friending code). Key confirmation is implicit: the first transport frame in
each direction fails to decrypt if the keys differ (ML-KEM's implicit rejection turns a tampered
ciphertext into a wrong key, never an error), and the connection closes.

## Rekeying

Each side rekeys **its own sending direction** after **65,536 frames or 10 minutes**, whichever
comes first: it sends one `REKEY` message (empty body) as the last frame under the old key, then
switches. The receiver rekeys its receiving direction right after reading that frame. A hybrid
connection older than 24 hours is closed and dialled again.

| Link | REKEY |
|---|---|
| Friend Houses (`DFH2`) | frame kind `0x12`, body 0 bytes |
| Away chat (`DAC2`) | phone to house: message kind `0x05`; house to phone: `0x86`; `req` 0, no body, never MORE |

`REKEY` is refused on `DFH1` and `DAC1` (it closes the connection).

## House to house: `DFH2`

```
caller   -> "DFH2"
caller   -> frame(IK msg 1)   payload: HELLO_v2 (210 B) || 0x01 || ek (1,184 B)
answerer -> frame(IK msg 2)   payload: HELLO_v2 (210 B) || ct (1,088 B)
```

- Prologue `domovoi-fh-session-v2-pq`; combiner label `fh-session`.
- `HELLO_v2` = address statement v2 (202 B) || sending epoch (8 B). A `DFH1` hello keeps the v1
  statement (169 B) || epoch, so a house before 1.6.0 never sees a layout it can't parse.
- Size caps, checked before anything is parsed: message 1 is exactly 1,491 bytes, message 2
  1,346 bytes.
- Frames are the 2-byte big-endian length and a Noise transport message, as on `DFH1`.

### Address statement v2

```
version u8 (=2) | house[32] | session[32] | onion[32] | issued_at u64 | flags u8 | pq_commit[32] | sig[64]
flags bit 0: this house speaks DFH2. Other bits: refused.
pq_commit  = SHA-256(the house's ML-DSA-65 public key, 1,952 bytes)
sig        = Ed25519 over len(ctx) || ctx || body, ctx = "domovoi-fh-address-v2"
```

The ML-DSA-65 key is made with the house keys and kept in `house-keys.json` (field
`mldsa65_seed`, the 32-byte FIPS 204 seed). **Nothing signs with it in 1.6.0**: only the
commitment travels, so a later Domovoi can switch to ML-DSA signatures without anyone
re-friending, and a forger with a quantum computer then can't slip in a key of their own.

Per friend, a house keeps (and never relaxes):

- **the statement version only goes up**: once a friend showed v2, a v1 statement from it is never
  taken as its address, whatever its `issued_at`;
- **`pq_commit` is sticky from first sight**: a v2 statement with another value is refused, and
  the friend shows "Can't connect safely … friend them again". Only a new friending changes it.
  The version and the commitment are taken from any verified statement whose `issued_at` is the
  one held or later (a house signs its v1 and v2 statements with one `issued_at`, and the v2 one
  may arrive second); only the address needs a newer statement, or a same-time one named in the
  answer to this house's own call.

### `CAPS` proto 4

A house that speaks `DFH2` says `proto 4` in its `CAPS` (3 otherwise).

### Learning, pinning and fallback (no downgrade)

A house speaks `DFH2`, `DFP3` and `DAC2`, says `CAPS 4` and sends v2 statements only when **both**
its core and its listener passed the start-up check (one ML-KEM round and one known-answer
decapsulation; the listener reports its result to the core). Otherwise it behaves exactly like a
1.5.0 house and shows "This house can't make future-proof connections right now".

A friend is **pinned** once a `DFH2` handshake with it completes, once it shows a v2 statement with
flag bit 0, or once its `CAPS` says 4 inside a `DFH1` call to a house that speaks `DFH2`.

| Situation | What the caller does |
|---|---|
| Friend pinned | `DFH2` only. A close before message 2 is a failed call. |
| Not pinned | `DFH2` first. **Only** a stream that closes before a complete message 2 falls back to `DFH1`; a bad message 2, a timeout, or a first frame that fails never does. A fallback is remembered for a day only once the friend has answered the `DFH1` call (its `PONG` after the `CAPS` check); a close at the `CAPS` check, which an upgraded friend does, remembers nothing (then `DFH2` again, and at once after a new statement from that friend). |
| Every `DFH1` call by a house that speaks `DFH2` | First `CAPS` (proto 4) and `PING`, and **nothing else until the `PONG`**. A friend recorded as older than 1.5.0 before this house upgraded is called without it. |

| Situation | What the answerer does |
|---|---|
| `DFH2`, this house speaks it | answers; reports the friend for pinning |
| `DFH2`, this house can't | closes on the unknown preface (before message 2) |
| `DFH1` from a pinned friend | closes without a word (unless an admin's allowance lasts) |
| `CAPS` ≥ 4 inside `DFH1` | pins the friend and closes **before** answering the `PING` |

A close after `CAPS 4` is a failed call: an upgraded house never records a friend as "older than
1.5.0" from a bare close. Result: two upgraded houses can't be pushed down to a classical
conversation, even on first contact; someone interfering with the stream can only make calls fail.
There are two narrow exceptions, both listed here so nothing is promised that the build doesn't do.
A friend this house recorded as older than 1.5.0 before it upgraded is still called without the
`CAPS` step (a real 1.4.x house closes on it), until that friend's own `CAPS` or a `DFH2` call shows
it is newer. And for the first moments after a start or a listener restart, while this house is not
ready, it calls the way 1.5.0 did; a pinned friend's house refuses such a call, and this house never
calls a pinned friend classically once it is ready but its own `DFH2` hello is still being written.

**An admin's allowance.** When a pinned friend went back to an older Domovoi, an admin may press
"Allow without future-proof protection" for that one friend: `DFH1` with it works for at most
**7 days**, or until its next completed `DFH2` handshake. It is logged (who, when, when it ended)
and shown on the friend's card. It never clears `pq_commit` or the statement version.

## Friending: pairing v3 (`DFP3`)

```
asker   -> "DFP3"
asker   -> frame(IKpsk2 msg 1)  payload: invite_id[16] || commitment[32] || 0x01 || ek (1,184 B)
inviter -> frame(IKpsk2 msg 2)  payload: nA[32] || ct (1,088 B)
asker   -> transport            nB[32] || statement v2 (202 B) || reach key[32] || name_len u8 || name
inviter -> transport            0x01
```

- Prologue `domovoi-fh-pairing-v3-pq`; combiner label `fh-pairing`; psk = the invite secret, as in v2.
- The 6-digit code: `SHA-256("domovoi-fh-code-v4" || h_pq || A || B || nA || nB) mod 1,000,000`.
- Friend file version byte **3** (signed; same layout as 2). An upgraded house hands out v3 files
  and answers each open friend file only on the pairing its version names (a v3 file on `DFP3`,
  a v2 file made before the update on `DFP2`). A house before 1.6.0 says a v3 file is "from a
  newer Domovoi".

## Friend limit on the pairing onion (both `DFP2` and `DFP3`)

A house has a friend limit (the household's choice, 42 unless an admin changes it; active friends
plus the requests it sent; each friend file it handed out is already a place held). The number
is never sent. When the inviting house is at that limit, and only after the
whole request checked out (so only someone holding the friend file learns it), its last frame is
`0x02` ("full") in place of `0x01` ("received"). No request is stored and the run does not count
against the friend file's tries. A house before this version doesn't know the byte: it sees a last
frame that isn't "received" and treats it as any other broken-off request (its generic "stopped"
message). A house that knows it shows "That house has reached its limit of friends."
on the request and tries again later. Nothing else on the wire changes: presence is local policy
(only close friends, up to 8, are pinged every 10 minutes and told "I'm back"; any friend is
connected to when there is something to send).

## Away chat: `DAC2`

```
phone -> "DAC2"
phone -> frame(IK msg 1)   payload: PHONE_HELLO (proto 2) || 0x01 || ek (1,184 B)
house -> frame(IK msg 2)   payload: HOUSE_HELLO (proto u16 = 2, max_picture u32) || ct (1,088 B)
```

- Prologue `domovoi-away-v2-pq`; combiner label `away`. `DAC1` is unchanged and its
  `PHONE_HELLO` says proto 1 only.
- The house answers `DAC2` only while it speaks it (same start-up rule as above, but away chat's own:
  its core and listener checks and the server identity's ML-DSA commitment, whatever the state of
  Friend Houses' key). While it merely hasn't finished starting (counted from the listener's own
  start) a classical hello from a pinned phone or a `DAC2` app is closed, not answered. Before the
  first phone is enrolled no listener runs: the enrolment waits (a bounded time) for the house to say
  it speaks `DAC2`, or that it can't, before signing, so the first document is a v2 one when the
  house speaks it; if neither comes the answer is `503 starting` and nothing is kept.
- **Pins.** The house pins each phone (by its current Noise key) the first time it completes `DAC2`
  and then refuses `DAC1` from that key; enrolling again at home starts over. Away chat has no
  `CAPS`, so the authenticated app version in `PHONE_HELLO` does that job: the house knows the first
  Android and the first iPhone app version that speak `DAC2`, and a `DAC1` hello from that version
  or later is refused **before message 2** and the phone pinned.
- **Signed documents v2.** While the house speaks `DAC2`, the enrolment and status documents carry
  `"pq": 1` and `"pq_id_commitment"` (base64 of SHA-256 of an ML-DSA-65 public key bound to the
  server identity, kept beside `server-identity.json`) and are signed under
  `domovoi-away-enroll-v2` / `domovoi-away-status-v2`. Stripping those fields breaks the
  signature; a v1 document (its own `-v1` context) can't carry them. A v2 document's `proto` is
  2 (a v1 document's is 1), and the enrolment answer's top-level `proto` always equals the signed
  document's: the phones refuse an answer whose top-level fields differ from it. The phone pins
  "this house speaks DAC2" and the commitment from a verified v2 document, or when a `DAC2`
  handshake completes (the house's static key was already authenticated in it); re-pairing at
  home resets the pin.
- **Phone fallback (not pinned yet).** A phone that hasn't pinned tries `DAC2` first and falls
  back to `DAC1` only when the house closed the stream before message 2. A connection reset
  before message 2 counts as closed (a 1.5 house closing on the unknown preface can reset). A
  timeout, a bad message 2, or one of the wrong size is a failure, never a fallback. A pinned
  phone never falls back.
- **What the phone says** (words in `domovoi/friend_houses/pq_labels.py`, `PHONE_CARD_*`).
  Connected with `DAC2`: future-proof. Not pinned and the house answered only `DAC1`: the house
  needs a Domovoi update. Pinned, with proof the house went back (a verified v1 document from
  it, a changed commitment, or the house closing `DAC2` before message 2): the house used to have
  future-proof protection, connect at home to check; this asserts nothing about why. When the
  house says it is 1.6.0 or later (capabilities `server_version`) yet its verified document at
  the home check is v1, its own start-up check of ML-KEM failed: the phone says the house
  couldn't turn on future-proof chat and that restarting it usually fixes this, in place of
  "needs a Domovoi update" (not pinned) or "used to have" (pinned and broken by that document;
  the pin stays broken and DAC1 stays refused). A pinned
  house that simply can't be reached while the phone is away (that can't be told apart from chat
  being off or the phone removed): only that it can't reach the house.

## Shards: several hidden addresses (1.6.0)

A friend's key sits in the descriptor of the hidden address (the onion) it uses, and Tor caps a
descriptor's size, so a house with many friends spreads them over several onions of its own, 64
friends each ("shards"). **Nothing on the wire changes**: no new frame, no version bump, and a
friend running any earlier version sees an ordinary address.

- **A friend's address is its shard's onion.** The `onion` field of the address statement (v1 and
  v2) a house gives a friend is the onion of the shard that friend is on. Being on another shard
  is, to a friend, an address change, which every version since 1.5.0 already follows (the
  statement's `issued_at` decides, as before).
- **Statements are per shard.** A house signs one statement per shard: the same house key,
  session key, `flags` and `pq_commit`, each with its own `onion`, signed together (so with the
  same `issued_at`). Every connection this house opens to a friend, and every answer its listener
  gives a friend, carries that friend's own shard's statement, never another's. A friend takes a
  statement that is newer than the one it holds, or of the SAME `issued_at` naming another onion
  when it is the answer to the friend's own call on an onion it doesn't name (the house moving
  it); never an older one, and never a same-time one carried on the house's own call (one begun
  just before a move finished still carries the old address). **Only a claim, until reached
  (1.6.0, R8M-FRIEND-2, -5, -6):** a statement that names an onion other than the one kept is held,
  not taken. The house calls that onion itself, with the friend's session key; only a session there
  that authenticates the friend and carries a statement naming that onion makes it the address
  (older statements and the same onion again follow the rules above). One new onion per friend an
  hour is looked at, and an onion that is not an Ed25519 point is ignored.
- **The listener tells shards apart by socket.** Each shard is its own onion service with its own
  unix socket, so a call arriving on shard N's socket is from a friend whose key is authorized on
  shard N. It is answered with the statement of the address this house wants that friend on (its
  own shard, which is N except while a move is under way or has just ended), whichever socket it
  called on, so an address a friend is leaving or its key may still be loaded on is never handed
  back. If that address's statement isn't available the call is refused, never answered with
  another. Noise IK authenticates the friend as before.
- **Shard 0 is the house's existing address.** A house that reached 1.6.0 with more friends than a
  shard holds keeps them all there and moves the extra ones (next point); every other friend stays
  where it is. A new
  shard is made only when every earlier one is full; a friend file reserves its place on a shard
  when it is made, and the friend made from it stays there. The friend's pairing, `CAPS` and every
  other frame are unchanged.
- **Moving a friend is an ordinary address change.** A house that has more friends than a shard
  holds (it reached 1.6.0 with them all on shard 0) moves the extra ones, a few at a time. Its key
  goes on the new shard, and the house waits before it sends anything new: it counts the key as ready only
  two minutes after a Tor reload or restart that included it completed. That is a time, not a check: the house
  knows the reload signal was delivered, not that Tor already serves the key. Until then every call keeps carrying
  the old shard's statement. From then on every call to that friend carries the
  new shard's statement (v1 or v2, as for any friend), and a call that friend makes on the OLD
  shard's address is answered with the new statement too (the listener knows the caller's key
  before it answers), so it never hands the old address back. The friend stays authorized on both
  shards until it has called in on the new one (an inbound session on the new shard's socket), or,
  if it never does, until seven days after the house first told it. A friend this house never
  managed to tell (no call of its own carrying the new statement worked) is not moved for ever:
  seven days after the move began it is put back on its old address and is not picked again for
  another seven days, so a friend that is never reached cannot hold one of the four places a house
  moves at once. Such a friend may still have learned the new address by calling in (the listener
  answers a ready mover with it), so whenever a move ends, finished or undone, the friend is marked
  to be told its address again. To make a quiet friend call in,
  the house sends its `CAPS` in the call that delivers the new statement: a house that speaks plugin
  mail (1.5.0 and later) answers a `CAPS` by calling back. No frame or version changes.
- **Backup.** Each shard's folder (its onion key and its clients) is in the whole-house backup. A
  shard restored without its key comes back as a different onion; the house says so, and tells the
  friends on it the new address.

## Keys a house keeps

| Key | Where | Backed up |
|---|---|---|
| ML-DSA-65 (Friend Houses) | `~/.domovoi/friend-houses/house-keys.json`, `mldsa65_seed` | yes (whole-house backup) |
| ML-DSA-65 (away chat, bound to the server identity) | `~/.domovoi/server-identity-pq.json` | yes |
| Hidden address keys, one per shard | `~/.domovoi/friend-houses/tor/data/hs-main*/` | yes (whole-house backup) |

A house restored without its key (from a backup made before 1.6.0) does not quietly make a new
one when friends (or phones) may have pinned the old commitment: it says so, and an admin can make
a new key, after which those friends friend this house again.

## Accepts nobody is waiting for

An `ACCEPT` for a request this house took back, that expired, or that matches
nothing is never answered `ACCEPT_OK`. Taking a request back, or its expiry,
takes the sender's Tor client key off this house's onion, so the sender is
stopped at Tor: its SOCKS port answers `0xF5` (client authorization wrong;
the client Tor's `SocksPort` has `ExtendedErrors`, without which C tor says
only "general failure"). A sender whose Tor still holds the old descriptor
can get through for up to a day and is closed at the handshake. Where the
sender is still listed but core won't have the accept, the listener answers
**`ACCEPT_NO`** (kind `0x42`, empty body; new in this release) after core
says so (`declined <id>` on the listener's stdin).

The accepting house keeps trying, and gives the friendship up when, on days in a
row that it was up and calling, and with no call from the other house since it
accepted, either:

* the other house said no (`0xF5` or `ACCEPT_NO`) on 3 days and 50 times, or
* there was no descriptor for the other house's onion (`0xF0`) while this
  house's Tor was shown to work (a call to another house got through in the
  last hour, or one of its own onions can be looked up), on 14 days and 200
  times: a house with no other friend that took the request back ends here, as
  does one gone or moved, or
* no accept is left to send (the house asked again and the request was then
  declined or expired) on 14 days.

A day with no countable try ends a run. A day on which a stream to the other
house opened, or Tor got as far as its introduction points (`0xF2`, `0xF3`,
`0xF7`), ends both runs and counts for neither; a refusal ends the silent run.
Each kind keeps its own count, so a house that is off every night doesn't
wipe the days it refused; only their confirmation, or a new request from them,
starts the counts again. In plain words: if the other house has not confirmed
and can't be found for 14 days in a row while yours is working, yours stops listing it
and tells you; ask again when they're back.
Every other failure counts as nothing: this house not ready, no Tor daemon,
"general failure", "host unreachable" (also a lookup Tor declines to repeat),
introduction or rendezvous failed (a house switched off in the last few hours), `0xF4` (no key
held here), time-outs (also a house with no network) and a connection closed
or dropped without `ACCEPT_NO`. Time this house was off counts as nothing.
While a request from that house waits here, nothing is given up, and a new
request starts the count again. It then drops the friend, says so on its page
and queues the removal notice below; a request of theirs that is waiting stays.

**A peer on an earlier version.** As the accepting house it never gives up: it
retries its accept until its own request row expires, then stops, and goes on
listing the other house (nothing tells its admin). As the asking house it
answers `ACCEPT_OK` to an accept it has no request for and drops it, so the
accepting house takes the friendship as confirmed and keeps listing it. A house
before 1.6.0 is never sent the removal notice and can't read it. A 1.6.0 or
1.6.1 house reads it, and drops its own queued notices after a few failed tries
(about 40 minutes) rather than 7 days. Removing the house from the list puts
either side right.

## Lock order (core's database, not the wire)

Every Friend Houses transaction locks in one order (the full list is at the
top of `domovoi/friend_houses/store.py`): the gate (exclusive for a removal,
block or replacing accept; shared for messages, lists, albums and shares),
friend rows, plugin pairs, the plugin sender row, the state row, other rows,
the settings row.

## The removal notice: `KIND_UNFRIEND` (1.6.0)

Envelope kind 5. Its body is its version (2) and the 16-byte tag of the
friendship it ends: SHA-256 of `domovoi-fh-friendship-v2`, the two house
keys in order, and the two reach keys the friendship was made with (the
asking house's from its request, the accepting house's from its accept),
in order, cut to 16 bytes. Each house holds one reach key's public half
and the other's private half, so both derive the same tag (the pairing
code was used before; on fast re-pairing the houses could keep different
codes, Testing r21). It is signed under its own context,
`domovoi-fh-unfriend-v1`. The receiver ignores it (acknowledged, nothing
changes) only when its tag is one of a friendship with that house that it
already ended (it remembers the last 8); otherwise, a tag that differs
from the current friendship's included, it is applied, and both tags are
logged as hash prefixes. A repeat is acknowledged and changes nothing. A
new friendship drops any notice still queued for that house. While a request
to that house is out, its notice is held (and its seven days start again):
declined, expired or taken back, it goes; accepted, it is dropped. A receiver keeps the requests made since (one from the sender waiting
for its answer, and its own to the sender); retries back
off (30 seconds rising to every 6 hours, and every waiting notice is due
again when the house starts) and go on for the whole seven days, and a notice that went out once counts as applied when the house then, twice
running, closes on the sender before message 2 (nothing of the sender's own,
and no dropped or silent stream, counts). The receiver acknowledges before its
listener's files change. A house removed before its `CAPS` came has the
notice queued waiting for its word: the sender says its own `CAPS`, and
until the word comes the removed house may still call it for `CAPS` and
`PING` only, for at most 24 hours. Past them, or at a `CAPS` without the
word, the notice is dropped and that way in closes at once (the listener
refuses it past the entry's `until`; a sweep every minute drops the row and
withdraws Tor's key). A notice whose word came keeps the usual retries and
seven days. A removal returns at once: the notice (or the `CAPS`) goes in
the background, and so does the reconcile that withdraws Tor's key (the
listener's files are rewritten at once).

A friend whose `CAPS` hasn't come yet but who speaks `DFH2` (a v2
statement, or pinned) is taken to read the notice: every released Domovoi
that speaks `DFH2` does, so the notice goes at once instead of waiting for
the word. A friend's `CAPS` is answered with this house's own whenever
this house's last went out more than 10 minutes before, so a house waiting
for a word gets it. A notice is
not given up for failing to reach the house or for being refused: it goes
when it is delivered, when its seven days are over, or when the two houses
become friends again. (A removed house can't call this one any more, so the
tries are this house's own.)

The listener remembers each house's last reported `CAPS` (a repeat is
reported within 12 an hour); that memory is forgotten whenever the house's
entry in `friends.json` changes (removed, asked again, friends again,
leaving), so a new friendship's first `CAPS` always reaches the core.
The core's own per-friend memory for fast transfer (when it last answered
a `CAPS` with its `STATUS`, the last `STATUS` it sent, its retries) is
keyed on the friendship and dropped when the friendship ends, so a
re-friend starts clean; a `CAPS` counts as answered only once the
`STATUS` actually went (Testing r24: kept per house, and marked before
the answer was tried, it left a share waiting 13+ minutes). A fast-transfer
`CAPS` that can't go is tried again after 30 s and 90 s.

Anything queued for a friend (messages, shared-list changes, share offers)
whose delivery can't reach it goes again after 30 s, then 90 s, counted
from the last time that house was reached (or from the start of the
friendship), before the 5-minute pass takes over. A house's onion can
take a few minutes to be reachable after its Tor restarted for its first
friend (Testing r24: the first chat to the accepting house waited
151-313 s). That restart is needed: a house's own onion is never added by
reload, because an onion's first client added by reload leaves it open for
a while (spike S1), and the core logs why at info.

A friend request and an accept that can't reach the other house go again on
their own ladder, +30, +60, +120 s and then every 120 s for about 11 minutes,
before the 5-minute pass takes over (Testing r25: Tor reloads or restarts
around an accept, and the asking house listed the friendship about 5.5
minutes later; retest 9: a new house's pairing address took about 4.5
minutes to be reachable, and the request then waited for the next pass).
Each try is one delivery pass under its lock, so tries never stack. A request the other house broke off partway is
not tried again. The asking house's listener answers an accept's `ACCEPT`
with `ACCEPT_OK` only once its core says it stored it (a `stored <id>` line
on the listener's stdin, the id the first 16 bytes of SHA-256 over
`domovoi-fh-accept` and a zero byte, the accepting house's key and the key it gave), so
an accept the listener's hourly event cap or the core dropped is tried
again rather than lost (Testing r26). When that cap refuses an event, the
listener logs "event limit reached" once for that house, until its hour
frees a place (Testing r27). Share offers and answers held for a friend
whose `CAPS` hadn't yet said fast transfer go as soon as that `CAPS` is
stored, not at the next pass (Testing r25: a share made right after a
re-friend waited 5-12 minutes).

Accepting a new friend reloads the client Tor (SIGHUP), and Tor drops its
used circuits when it reloads: messages to existing friends can pause
once, for up to about 44 s (Testing R3), then go on by themselves.
Avoiding it would need Tor's control port, which Domovoi doesn't open.

Removing and re-friending the same house many times in a row can delay
requests and accepts between the two by up to about an hour. Every
re-friend's connects and accept count against that house's hourly event
cap, so a few dozen re-friends in minutes fill it, and the next accept
goes only once the hour frees a place (Testing r28: 37 re-friends in 11
minutes hit the cap; the waiting accept arrived about an hour later).
Tor can add a shorter stall of its own: each re-friend changes the keys
on both onions, and a house that looks up its friend's onion before the
friend's new descriptor has reached the directories gets the old one,
which it can't decrypt ("Client authorization for requested onion
address is invalid"). Tor then won't ask those directories for that
onion again for up to 15 minutes. Domovoi has no Tor control port to
clear this, and restarting Tor for it would cut every other friend off.
In both cases the retries deliver afterwards and nothing is lost.
Re-friending at a normal pace (Testing r28: one every 150 s for 45
minutes) meets neither.

Pairing changes an admin makes (a friend file made or withdrawn, a file
imported, a request accepted or taken back) return at once: the listener's
files are rewritten straight away and Tor follows in the background.
Tor's reloads stay at least 60 s apart; a change inside that time rides
the next reload. A new friend file (with its pairing address) is
only handed out once Tor has that address; until then the page says it is
being set up.

Tor's container has no restart policy: only the core starts it, with the
settings in force then (Testing r24: with `on-failure`, Docker brought it
back after a reboot with an old internet answer). The core checks every
minute that a Tor it wants is running and starts a crashed one again with
the current settings; after 5 crashes in 10 minutes it stops and says so
on the Friend Houses page, until Friend Houses is turned off and on or
Domovoi restarts.

A friend request from a house that is a current friend here, on a friend
file still open here and with another code than the friendship's, is a
new pairing: on that house's side the old friendship is over (its notice
was lost), so the old row goes and the request is taken. A request with
the friendship's own code, or a resend on a used file, is dropped as a
repeat.

Test note: the listener reads only its own files (`friends.json` and the
rest), which the core rewrites at each reconcile; it never reads the
database. So a test that back-dates a waiting notice in the database must
also back-date the entry's `until` in `friends.json` (or wait for the
minute's sweep, which drops the row and reconciles). This is on purpose:
the listener runs in its own container with no database access, and the
cutoff it enforces is the `until` it was given. A house sends it when it removes
a friend (never when it blocks one), only to a friend whose own `CAPS` said
the feature word `core_unfriend`, after its own `CAPS` on that connection;
the listener takes it only after a `CAPS` saying that word on the same
connection, on the fast-transfer signalling budget. The receiving house
drops the friendship if, and only if, the sender is a current friend;
anything else is acknowledged and changes nothing. See
`domovoi/friend_houses/goodbye.py`.

### `CAPS` feature words (1.6.0)

Since 1.6.0 every `CAPS` a house sends also lists its feature words beside
the apps: entries shaped like app slugs, reserved so no app can take one
(`plugin_wire.FEATURES`; today only `core_unfriend`, "takes the removal
notice"). Every house since 1.5.0 parses them; an older one stores them with
the apps and never acts on them, and the `CAPS` still holds at most 32
entries (apps get 31). The words don't depend on the protocol number, fast
transfer or apps: a house's `CAPS` is due to every friend not known to be
older than 1.5.0 at each start, on a new friendship, and back to a friend
whose `CAPS` shows a word for the first time, so two houses with
everything else off still learn what the other knows.

## Share offers: `KIND_SHARE` (1.6.0)

Photos and files between friend houses are offered in a small
signed envelope of kind 4, sent as a normal `MESSAGE` so it waits in the
outbox like a text message. It is signed under its own context,
`domovoi-fh-share-v1`, and a listener takes it only after a `CAPS` saying
fast transfer (proto 3 or later) on the same connection, charged to the
fast-transfer signalling budget. So the sending house says its `CAPS` on
that connection before its first share envelope (DFH2 calls and plain DFH1
calls carry none of their own; a DFH1 fallback's check already did, and a
session sends one `CAPS` at most), and it sends share envelopes only to a
friend whose own `CAPS` said proto 3 or later: an older house never gets
one. The body layout (offer and answer), its bounds and the order of
refusals are in `domovoi/friend_houses/share_wire.py`. The photos
themselves never travel over Tor: they move over fast transfer, where the
first message on the share is its index (per item: size and the SHA-256 of
its chunk-hash list), whose SHA-256 must equal the `hashlist` in the
signed offer before anything else moves.

Files (purpose 2) use the same offer: each item's name (at most 100
bytes, cleaned again by the receiver), type, size and the flag the sender
saw (0 none, 1 program, 2 locked zip, 3 zip inside a zip, 4 old-format
Office file), with a zero photo id and no date; the note (at most 200
characters) rides in the offer. Over fast transfer they move under the
attempt purpose `files`, item by item, exactly as photos do.

Shared albums ride the shared-state layer as a space of kind 2 (album),
with the ops `share`, `add`, `remove`, `title` and `leave`; the receiving
house applies only the ops of the house that shared the album.
