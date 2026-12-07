# Fast transfer behind simulated NATs

The P1 check of the 1.6.0 transport design (TRANSPORT.md section 13): two
friend houses behind two simulated routers connect, or fail with the right
reason, in every network situation of section 5 that a Linux machine can
simulate.

- `natlab.py`: the driver. It builds a fake internet and, for each row of the
  matrix, two houses, each one a network namespace behind its own router
  namespace (iptables NAT), sometimes behind a second router. It runs the real
  helper (`domovoi/fh_direct/src/main.js`) in each house and drives the pair
  the way core does: `prepare`, `probe-nat`, core's own candidate list and
  step order, the OFFER and ANSWER through core's wire code (the driver
  carries them in place of Tor, with a simulated Tor delay before each GO),
  then on a connection the Test's 4 MiB each way, which the helper checks
  chunk by chunk. A table at the end compares each row with what it expects;
  any mismatch exits 1.
- `stun_server.js`: two fake STUN servers on the fake internet, built on the
  helper's own STUN code. Their log shows which public mapping each house got.

It needs Linux and root, and changes nothing outside its own namespaces
(named `nlab-...`, removed at the end, and at the start of the next run if a
run crashed). CI runs it in the `fh-natlab` job on a throwaway runner. Don't
run it on a machine that serves a house.

```sh
(cd domovoi/fh_direct && npm ci --ignore-scripts)
python3 -m pip install --require-hashes -r .github/ci-natlab-requirements.txt   # SQLAlchemy, for the core import
sudo "$(command -v python3)" -I scripts/dev/fh_direct_natlab/natlab.py --node "$(command -v node)"
sudo ... natlab.py --only both_keep_port,udp_blocked --parallel 2
```

## What the lab's routers are

Every house's LAN address is 192.168.1.100 (two houses with the same address,
as at many real homes), except in `same_network`, where the second house is
192.168.1.101 on the first house's router.

| Kind | Rules |
|---|---|
| keeps port (endpoint-independent, port-keeping) | `MASQUERADE` (Linux keeps the source port when it's free and reuses one mapping for every destination) |
| changes port (per destination) | `MASQUERADE --random-fully` |
| UDP blocked | keeps port, plus `FORWARD -p udp -j DROP` |
| carrier NAT | a second "keeps port" router in front, on 100.64.0.0/24 |
| two routers in a row | a second "keeps port" router in front, on 192.168.0.0/24 |
| port forward | `DNAT` of 6372/udp to the house (on its own router, or on both) |
| UPnP | the same DNAT, plus the router's UPnP answer filled into the helper's report |
| IPv6 | a global address (2001:db8::/32) behind a stateful firewall: replies in, nothing unasked in |

Every router drops anything unasked from outside to itself (`INPUT -i wan
--ctstate NEW -j DROP`), as home routers do. That also matters for the punch:
without it, a friend's first probe reaching the router before the house's own
probe leaves Linux a conntrack entry that makes it give the house's probe a
different port.

## The matrix

House a starts the Test (the initiator); house b answers.

| Row | Section 5 | House a / house b | Expected |
|---|---|---|---|
| `same_network` | Both houses on the same network | both on one router | connected: punch, LAN |
| `upnp_b` | Either house has UPnP or NAT-PMP that works | changes port / UPnP | connected: dial, UPnP |
| `forward_b` | Either house has a manual port forward that works | changes port / changes port + forward | connected: dial, forward |
| `forward_a` | (the same, on this house: the dial back) | changes port + forward / changes port | connected: dial back, forward |
| `ipv6_both` | Both have IPv6 | changes port + IPv6 / the same | connected: dial (or punch), IPv6 |
| `both_keep_port` | Both routers keep one mapping per port | keeps port / keeps port | connected: punch, STUN |
| `tor_slow_to_responder` | (the same, the GO 2.5 s late at the friend) | keeps / keeps | connected: punch, STUN |
| `tor_slow_to_initiator` | (the same, the friend starting 2 s first) | keeps / keeps | connected: punch, STUN |
| `one_changes_port` | One router changes port per destination | changes port / keeps port | failed: `no_packets`, "makes direct connections hard" |
| `both_change_port` | Both routers change port per destination | changes / changes | failed: `both_strict` |
| `cgn_punch` | Carrier NAT (the punch) | carrier NAT / keeps port | connected: punch, STUN |
| `cgn_own_forward` | Carrier NAT (a forward there doesn't help) | carrier NAT + forward on own router / changes port | failed: `no_packets` |
| `cgn_friend_forward` | Carrier NAT (the friend's forward works) | carrier NAT / changes port + forward | connected: dial, forward |
| `two_routers_inner_only` | Two routers in a row (inner forward only) | ISP box + forward on own router / changes port | failed: `no_packets` |
| `two_routers_both` | Two routers in a row (forward on both) | ISP box + forward on both / changes port | connected: dial back, forward |
| `udp_blocked` | UDP blocked outright | UDP blocked / keeps port | failed: `no_packets`, NAT label `udp_blocked`, "doesn't allow direct connections at all" |
| `lookups_off` | Outside lookups off, no UPnP, no forward | lookups off / keeps port | failed: `no_packets`, "Asking outside servers is off" |

Each connected row also checks that both helpers mixed core's post-quantum
psk into the stream (`pq: true`) and that 4 MiB moved each way intact.

## Not simulated

- **A Mac house** (section 5's last row): a gate in core, not a network
  (`direct.local_gate`, Python unit tests).
- **UPnP and NAT-PMP talk with a real router**: no UPnP server runs here. A
  UPnP mapping is a DNAT rule plus the router's answer filled in by the
  driver; `upnpc`/`natpmpc` parsing, mapping and read-back are unit tests
  (`domovoi/fh_direct/test/units.test.js`).
- **The carrier-NAT and two-routers labels**: the helper tells them only from
  the router's UPnP "external address". The connection outcomes of both rows
  are simulated; the labels are unit tests (`nat.routerSituation`).
- **A router that keeps one mapping per port under another number**
  (`one_mapping`): Linux NAT keeps the port when it's free and otherwise picks
  a random one per connection; it can't map one port to another fixed number
  for every destination.
