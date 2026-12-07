#!/usr/bin/env python3
"""Two friend houses behind simulated NATs: the fast-transfer matrix.

TRANSPORT.md 13 (P1): "two harness houses behind two simulated NATs
connect or fail with the right reason in every row of section 5 that can
be simulated". This lab builds, with Linux network namespaces:

* a fake internet (namespace ``nlab-inet``: a bridge, two fake STUN servers
  on 203.0.113.10 and .11, routes for the houses' IPv6 prefixes);
* for each matrix row, two houses. Each house is a namespace with one LAN
  address (192.168.1.100 in both houses, as at many real homes) behind a
  router namespace that does NAT with iptables, sometimes behind a second
  router (carrier NAT, or an internet provider's box);

then runs the real helper (``domovoi/fh_direct/src/main.js``, Node) in each
house and drives the pair the way core does: ``prepare``, ``probe-nat``,
core's own candidate list (``direct_service.candidates``), the OFFER and
ANSWER encoded and parsed with core's wire code (in place of Tor), core's
step order (``direct.step_order``), the GOs with a simulated Tor delay, and
on a connection the Test's 4 MiB each way, which the helper checks chunk by
chunk against the hash list. Each row ends in "connected" (with the step
and the kind of address that worked) or "failed" (with the reason code
from TRANSPORT.md 3.3); a table at the end compares that with what the
row expects. Any mismatch exits 1.

Linux only, as root: it creates namespaces, veth pairs and iptables rules,
and removes them all at the end (and any left over from an earlier run).
It never touches the machine's own network namespace beyond creating veth
pairs that it moves away at once. CI runs it on a throwaway runner
(.github/workflows/ci.yml, job fh-natlab); see README.md here.

Usage (repo root, after ``npm ci --ignore-scripts`` in domovoi/fh_direct and
``pip install --require-hashes -r .github/ci-natlab-requirements.txt``, the
SQLAlchemy that the core import needs):

    sudo "$(command -v python3)" -I scripts/dev/fh_direct_natlab/natlab.py --node "$(command -v node)"
    ... --only both_keep_port,udp_blocked    # some rows only
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from domovoi.friend_houses import direct as dr  # noqa: E402
from domovoi.friend_houses import direct_service as ds  # noqa: E402
from domovoi.friend_houses import direct_wire as dw  # noqa: E402

HELPER = REPO / "domovoi" / "fh_direct" / "src" / "main.js"
STUN_JS = Path(__file__).resolve().parent / "stun_server.js"
PREFIX = "nlab-"
INET = PREFIX + "inet"
PORT = dr.DEFAULT_PORT  # 6372, every house
STUN = (("stun1.natlab.test", "203.0.113.10"), ("stun2.natlab.test", "203.0.113.11"))
STUN_PORT = 3478
HOME_IP = "192.168.1.100"
STEP_CODES = {"dial": dw.Step.DIAL, "punch": dw.Step.PUNCH, "dial_back": dw.Step.DIAL_BACK}
STEP_NAMES = {v: k for k, v in STEP_CODES.items()}


def say(text: str) -> None:
    print(text, flush=True)


# ─── the machine: namespaces, links, rules ────────────────────────────────


class Lab:
    """Every namespace, veth and process this run made, so it can all go."""

    def __init__(self, log=say) -> None:
        self.log = log
        self.namespaces: list[str] = []
        self.links = 0
        self.public = 1  # 198.51.100.<n>, n = 2...
        self.v6_wan = 1  # 2001:db8:ffff::<n>

    def sh(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        self.log("  $ " + " ".join(args))
        r = subprocess.run(args, capture_output=True, text=True)
        if check and r.returncode != 0:
            raise LabError(f"`{' '.join(args)}` failed ({r.returncode}): {r.stderr.strip() or r.stdout.strip()}")
        return r

    def ns(self, name: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return self.sh("ip", "netns", "exec", name, *args, check=check)

    def netns(self, name: str, *, hosts: bool = False) -> str:
        self.sh("ip", "netns", "add", name)
        self.namespaces.append(name)
        self.sh("ip", "-n", name, "link", "set", "lo", "up")
        # Bridged frames must not go through iptables (br_netfilter may be
        # loaded on the runner): the routers' rules see routed packets only.
        self.ns(name, "sysctl", "-qw", "net.bridge.bridge-nf-call-iptables=0", check=False)
        if hosts:
            # `ip netns exec` puts /etc/netns/<name>/hosts over /etc/hosts:
            # the helper finds the fake STUN servers by name, like real ones.
            d = Path("/etc/netns") / name
            d.mkdir(parents=True, exist_ok=True)
            (d / "hosts").write_text("127.0.0.1 localhost\n" + "".join(f"{ip} {n}\n" for n, ip in STUN))
        return name

    def bridge(self, name: str) -> None:
        # A fixed MAC: a Linux bridge without one takes the lowest MAC of
        # its ports and changes it as ports join. On the fake internet the
        # rows' routers join one after another, so a router that learned
        # the gateway's MAC (its ping at build time) kept sending to a MAC
        # the bridge no longer had; the bridge passed those frames up as
        # "for another host" and IP dropped them. Every STUN request (sent
        # via the gateway) was lost, while router-to-router traffic (same
        # subnet, no gateway) got through: CI run 47931251355.
        self.sh("ip", "-n", name, "link", "add", "br0", "address", bridge_mac(name), "type", "bridge")
        self.sh("ip", "-n", name, "link", "set", "br0", "up")

    def plug(self, parent: str, child: str, child_if: str) -> None:
        """A veth from the parent's bridge br0 to `child_if` in the child."""
        self.links += 1
        a, b = f"nlabv{self.links}a", f"nlabv{self.links}b"
        port = f"p{self.links}"
        self.sh("ip", "link", "add", a, "type", "veth", "peer", "name", b)
        self.sh("ip", "link", "set", a, "netns", parent)
        self.sh("ip", "-n", parent, "link", "set", a, "name", port)
        self.sh("ip", "-n", parent, "link", "set", port, "master", "br0")
        self.sh("ip", "-n", parent, "link", "set", port, "up")
        self.sh("ip", "link", "set", b, "netns", child)
        self.sh("ip", "-n", child, "link", "set", b, "name", child_if)
        self.sh("ip", "-n", child, "link", "set", child_if, "up")

    def addr(self, name: str, dev: str, cidr: str) -> None:
        if ":" in cidr:  # IPv6: no duplicate-address wait, usable at once
            self.sh("ip", "-n", name, "-6", "addr", "add", cidr, "dev", dev, "nodad")
        else:
            self.sh("ip", "-n", name, "addr", "add", cidr, "dev", dev)

    def route(self, name: str, dest: str, via: str) -> None:
        self.sh("ip", "-n", name, *(["-6"] if ":" in via else []), "route", "add", dest, "via", via)

    def next_public(self) -> str:
        self.public += 1
        return f"198.51.100.{self.public}"

    def teardown(self) -> None:
        for name in reversed(self.namespaces):
            self.sh("ip", "netns", "del", name, check=False)
            shutil.rmtree(Path("/etc/netns") / name, ignore_errors=True)
        self.namespaces.clear()


def bridge_mac(namespace: str) -> str:
    """A fixed, locally administered unicast MAC for a namespace's bridge."""
    digest = hashlib.sha256(namespace.encode()).digest()
    return ":".join(f"{b:02x}" for b in (bytes([0x02]) + digest[:5]))


def stun_why(report: dict[str, Any]) -> str:
    """Where a NAT label came from, per STUN server: "answered in N ms", "no
    answer within N ms" or "no lookup sent"."""
    parts = []
    for x in report.get("stun") or []:
        if x.get("ok"):
            parts.append(f"{x.get('name')} answered in {x.get('ms')} ms")
        elif x.get("sent"):
            parts.append(f"{x.get('name')}: no answer within {x.get('ms')} ms")
        else:
            parts.append(f"{x.get('name')}: no lookup sent")
    return "; ".join(parts) or "no servers asked"


class LabError(Exception):
    """The lab itself broke (a command failed, a house can't reach the
    fake internet): not a finding about the helper."""


def leftovers(lab: Lab) -> None:
    """What a run that crashed left behind: its namespaces, their hosts
    files, and a veth not yet moved out of this namespace."""
    out = subprocess.run(["ip", "netns", "list"], capture_output=True, text=True).stdout
    for line in out.splitlines():
        name = line.split()[0] if line.split() else ""
        if name.startswith(PREFIX):
            lab.sh("ip", "netns", "del", name, check=False)
            shutil.rmtree(Path("/etc/netns") / name, ignore_errors=True)
    out = subprocess.run(["ip", "-o", "link", "show"], capture_output=True, text=True).stdout
    for line in out.splitlines():
        parts = line.split(":")
        name = parts[1].strip().split("@")[0] if len(parts) > 1 else ""
        if name.startswith("nlabv"):
            lab.sh("ip", "link", "del", name, check=False)


def build_internet(lab: Lab) -> None:
    lab.log("the fake internet: one bridge, two STUN servers, IPv6 routes to the houses")
    lab.netns(INET)
    lab.bridge(INET)
    lab.addr(INET, "br0", "198.51.100.1/24")
    lab.addr(INET, "br0", "2001:db8:ffff::1/64")
    for _, ip in STUN:
        lab.addr(INET, "lo", f"{ip}/32")
    lab.ns(INET, "sysctl", "-qw", "net.ipv6.conf.all.forwarding=1")


# ─── one house: home, its router(s), their NAT rules ──────────────────────


@dataclass
class HouseSpec:
    """One friend house in a row.

    nat:      "keeps" (endpoint-independent, port-keeping: plain MASQUERADE),
              "random" (a new port per destination: MASQUERADE --random-fully),
              "blocked" (keeps, but the router drops all UDP).
    outer:    None, "cgn" (carrier NAT: a second router on 100.64.0.0/10 in
              front, run by the internet provider) or "isp_box" (two routers
              in a row: the provider's box on 172.16.0.0/24 in front).
    forward:  "", "inner" or "both": a manual port forward of 6372/udp
              (a DNAT rule) on the house's own router, or on both routers;
              the house's "I set up a port forward" switch is on with it.
    upnp:     the house's router "speaks UPnP": the mapping is a real DNAT
              rule, and the router's UPnP answer (mapping ok, external
              address) is filled into the helper's report here, because the
              lab runs no UPnP server (UPnP itself is covered by unit tests).
    ipv6:     a global IPv6 address, behind a stateful IPv6 firewall
              (replies in, nothing unasked in), like most home routers.
    lookups:  outside (STUN) lookups on; off is "Don't ask outside servers".
    """

    nat: str = "keeps"
    outer: str | None = None
    forward: str = ""
    upnp: bool = False
    ipv6: bool = False
    lookups: bool = True

    def settings(self) -> dr.Settings:
        return dr.Settings(enabled=True, cap_accepted_at=1.0, upnp=self.upnp, forward=bool(self.forward),
                           punch=True, no_outside_lookups=not self.lookups,
                           stun=tuple((n, STUN_PORT) for n, _ in STUN))

    def label(self) -> str:
        bits = [{"keeps": "keeps port", "random": "changes port", "blocked": "UDP blocked"}[self.nat]]
        if self.outer:
            bits.append({"cgn": "behind carrier NAT", "isp_box": "behind an ISP box"}[self.outer])
        if self.forward:
            bits.append("forward on " + ("own router" if self.forward == "inner" else "both routers"))
        if self.upnp:
            bits.append("UPnP")
        if self.ipv6:
            bits.append("IPv6")
        if not self.lookups:
            bits.append("lookups off")
        return ", ".join(bits)


@dataclass
class House:
    spec: HouseSpec
    home: str
    routers: list[str]
    public: str  # the outermost router's public address


def nat_rules(lab: Lab, router: str, nat: str, forward_to: str | None) -> None:
    ipt = ("ip", "netns", "exec", router, "iptables")
    # Nothing unasked reaches the router itself from outside. Besides being
    # what home routers do, dropping it here keeps an early probe from the
    # friend from leaving a conntrack entry that would make this router pick
    # another port for the house's own outgoing probes (a Linux NAT trap).
    lab.sh(*ipt, "-A", "INPUT", "-i", "wan", "-m", "conntrack", "--ctstate", "NEW,INVALID", "-j", "DROP")
    masq = ["-t", "nat", "-A", "POSTROUTING", "-o", "wan", "-j", "MASQUERADE"]
    if nat == "random":
        masq.append("--random-fully")
    lab.sh(*ipt, *masq)
    if nat == "blocked":
        lab.sh(*ipt, "-A", "FORWARD", "-p", "udp", "-j", "DROP")
    if forward_to:
        lab.sh(*ipt, "-t", "nat", "-A", "PREROUTING", "-i", "wan", "-p", "udp", "--dport", str(PORT),
               "-j", "DNAT", "--to-destination", f"{forward_to}:{PORT}")


def build_router(lab: Lab, name: str, parent: str, wan: str, gw: str, lan: str) -> None:
    lab.netns(name)
    lab.bridge(name)
    lab.addr(name, "br0", lan)
    lab.plug(parent, name, "wan")
    lab.addr(name, "wan", wan)
    lab.route(name, "default", gw)
    lab.ns(name, "sysctl", "-qw", "net.ipv4.ip_forward=1")


def build_house(lab: Lab, tag: str, spec: HouseSpec, *, v6_site: str, router: str | None = None,
                home_ip: str = HOME_IP) -> House:
    """`tag`: a short unique name ("3a"). With `router`, the home joins that
    router's LAN (two houses on the same network) instead of getting one."""
    home = f"{PREFIX}{tag}"
    if router is not None:
        lab.netns(home, hosts=True)
        lab.plug(router, home, "eth0")
        lab.addr(home, "eth0", f"{home_ip}/24")
        lab.route(home, "default", "192.168.1.1")
        return House(spec, home, [router], "")
    inner = f"{PREFIX}{tag}-r"
    public = lab.next_public()
    if spec.outer:
        outer = f"{PREFIX}{tag}-o"
        mid = "100.64.0" if spec.outer == "cgn" else "172.16.0"
        build_router(lab, outer, INET, f"{public}/24", "198.51.100.1", f"{mid}.1/24")
        build_router(lab, inner, outer, f"{mid}.2/24", f"{mid}.1", "192.168.1.1/24")
        # The provider's NAT (or box) keeps one mapping per port; the house's
        # own router has the row's NAT kind.
        nat_rules(lab, outer, "keeps", f"{mid}.2" if spec.forward == "both" else None)
        routers = [inner, outer]
    else:
        build_router(lab, inner, INET, f"{public}/24", "198.51.100.1", "192.168.1.1/24")
        routers = [inner]
    nat_rules(lab, inner, spec.nat, home_ip if (spec.forward or spec.upnp) else None)
    lab.netns(home, hosts=True)
    lab.plug(inner, home, "eth0")
    lab.addr(home, "eth0", f"{home_ip}/24")
    lab.route(home, "default", "192.168.1.1")
    if spec.ipv6:
        if spec.outer:
            raise LabError("IPv6 behind two routers isn't built by this lab")
        lab.v6_wan += 1
        wan6 = f"2001:db8:ffff::{lab.v6_wan:x}"
        lab.addr(inner, "wan", f"{wan6}/64")
        lab.addr(inner, "br0", f"2001:db8:{v6_site}::1/64")
        lab.addr(home, "eth0", f"2001:db8:{v6_site}::100/64")
        lab.route(inner, "default", "2001:db8:ffff::1")
        lab.route(home, "default", f"2001:db8:{v6_site}::1")
        lab.route(INET, f"2001:db8:{v6_site}::/64", wan6)
        lab.ns(inner, "sysctl", "-qw", "net.ipv6.conf.all.forwarding=1")
        ip6t = ("ip", "netns", "exec", inner, "ip6tables")
        lab.sh(*ip6t, "-A", "FORWARD", "-i", "wan", "-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED",
               "-j", "ACCEPT")
        lab.sh(*ip6t, "-A", "FORWARD", "-i", "wan", "-j", "DROP")
        lab.sh(*ip6t, "-A", "INPUT", "-i", "wan", "-p", "udp", "-j", "DROP")
    return House(spec, home, routers, public)


# ─── the helper, driven like core drives it ───────────────────────────────


class Helper:
    """One helper process in a house's namespace: JSON orders in, JSON out."""

    def __init__(self, house: House, name: str, node: str, log) -> None:
        self.house = house
        self.name = name
        self.node = node
        self.log = log
        self.proc: asyncio.subprocess.Process | None = None
        self.ids = 0
        self.waiting: dict[int, asyncio.Future] = {}
        self.ready: asyncio.Future | None = None
        self.tasks: list[asyncio.Task] = []

    async def start(self) -> dict[str, Any]:
        self.ready = asyncio.get_running_loop().create_future()
        self.log(f"  [{self.name}] start the helper in {self.house.home}")
        self.proc = await asyncio.create_subprocess_exec(
            "ip", "netns", "exec", self.house.home, self.node, str(HELPER), "--port", str(PORT),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=1 << 20)
        self.tasks = [asyncio.create_task(self._read()), asyncio.create_task(self._errors())]
        try:
            return await asyncio.wait_for(self.ready, 20.0)
        except asyncio.TimeoutError:
            raise LabError(f"{self.name}: the helper didn't say it was ready in 20 s") from None

    async def _read(self) -> None:
        assert self.proc and self.proc.stdout
        async for raw in self.proc.stdout:
            try:
                msg = json.loads(raw)
            except ValueError:
                self.log(f"  [{self.name}] not JSON: {raw[:200]!r}")
                continue
            fut = self.waiting.pop(msg.get("id"), None) if "id" in msg else None
            if fut is not None and not fut.done():
                fut.set_result(msg)
            elif msg.get("ev") == "ready" and self.ready and not self.ready.done():
                self.ready.set_result(msg)
            else:
                self.log(f"  [{self.name}] event: {msg}")

    async def _errors(self) -> None:
        assert self.proc and self.proc.stderr
        async for raw in self.proc.stderr:
            self.log(f"  [{self.name}] log: {raw.decode(errors='replace').rstrip()}")

    async def call(self, op: str, timeout: float, **fields: Any) -> dict[str, Any]:
        assert self.proc and self.proc.stdin
        self.ids += 1
        order = {"id": self.ids, "op": op, **fields}
        fut = asyncio.get_running_loop().create_future()
        self.waiting[self.ids] = fut
        shown = {k: v for k, v in order.items() if k not in ("remote_key", "remote_token", "psk")}
        self.log(f"  [{self.name}] -> {json.dumps(shown)}")
        self.proc.stdin.write((json.dumps(order) + "\n").encode())
        await self.proc.stdin.drain()
        try:
            out = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self.waiting.pop(order["id"], None)
            self.log(f"  [{self.name}] <- no answer to {op} in {timeout:.0f} s")
            # Not an event the helper sends: a row never passes on it.
            return {"ev": "lab_no_answer", "op": op}
        self.log(f"  [{self.name}] <- {json.dumps(out)}")
        return out

    async def stop(self) -> None:
        if self.proc is None:
            return
        if self.proc.returncode is None:
            try:
                assert self.proc.stdin
                self.proc.stdin.close()  # core went away: the helper cleans up and exits
                await asyncio.wait_for(self.proc.wait(), 10.0)
            except Exception:  # noqa: BLE001 - whatever went wrong, it must not outlive the row
                if self.proc.returncode is None:
                    self.proc.kill()
                    await self.proc.wait()
        for t in self.tasks:
            t.cancel()


# ─── the matrix ───────────────────────────────────────────────────────────


@dataclass
class Row:
    """One situation. House a starts the Test (the initiator), b answers.

    expect: outcome "connected" with `step` (one name, or a tuple of names
    that are all fine) and `kind` (the kind of address the dialling side
    reached; for dial_back, the responder's view), or "failed" with
    `reason`. nat_a / nat_b: the NAT label each helper must report.
    hint: words the page's network sentence for house a must contain.
    offer_kinds / answer_kinds: kinds of address the OFFER (house a's) or
    the ANSWER (house b's) must carry, so a failure row fails with the
    address it is about on offer, not for want of it.
    """

    id: str
    section5: str
    a: HouseSpec
    b: HouseSpec
    expect: dict[str, Any]
    same_network: bool = False
    rtt: float = 1.0          # Tor's round trip, as core measures it before GO
    go_latency: float = 0.7   # how long the GO takes to reach the responder over "Tor"


ROWS: list[Row] = [
    Row("same_network", "Both houses on the same network",
        HouseSpec(), HouseSpec(), {"outcome": "connected", "step": "punch", "kind": "lan"}, same_network=True),
    Row("upnp_b", "Either house has UPnP or NAT-PMP that works",
        HouseSpec(nat="random"), HouseSpec(upnp=True),
        {"outcome": "connected", "step": "dial", "kind": "upnp", "nat_a": "changes_port"}),
    Row("forward_b", "Either house has a manual port forward that works (the friend's)",
        HouseSpec(nat="random"), HouseSpec(nat="random", forward="inner"),
        {"outcome": "connected", "step": "dial", "kind": "forward"}),
    Row("forward_a", "Either house has a manual port forward that works (this house's: dial back)",
        HouseSpec(nat="random", forward="inner"), HouseSpec(nat="random"),
        {"outcome": "connected", "step": "dial_back", "kind": "forward"}),
    Row("ipv6_both", "Both have IPv6",
        HouseSpec(nat="random", ipv6=True), HouseSpec(nat="random", ipv6=True),
        # dial_back fails (the friend's firewall lets nothing unasked in);
        # its probes leave a pinhole, so the dial usually wins, else the punch.
        {"outcome": "connected", "step": ("dial", "punch"), "kind": "ipv6"}),
    Row("both_keep_port", "Both routers keep one mapping per port",
        HouseSpec(), HouseSpec(),
        {"outcome": "connected", "step": "punch", "kind": "stun", "nat_a": "keeps_port", "nat_b": "keeps_port"}),
    Row("tor_slow_to_responder", "Both keep one mapping per port; GO reaches the friend 2.5 s late",
        HouseSpec(), HouseSpec(), {"outcome": "connected", "step": "punch", "kind": "stun"},
        rtt=1.0, go_latency=3.0),
    Row("tor_slow_to_initiator", "Both keep one mapping per port; the friend starts 2 s first",
        HouseSpec(), HouseSpec(), {"outcome": "connected", "step": "punch", "kind": "stun"},
        rtt=4.0, go_latency=0.05),
    Row("one_changes_port", "One router changes port per destination, the other doesn't",
        HouseSpec(nat="random"), HouseSpec(),
        {"outcome": "failed", "reason": "no_packets", "nat_a": "changes_port", "nat_b": "keeps_port",
         "hint": "makes direct connections hard"}),
    Row("both_change_port", "Both routers change port per destination",
        HouseSpec(nat="random"), HouseSpec(nat="random"),
        {"outcome": "failed", "reason": "both_strict", "nat_a": "changes_port", "nat_b": "changes_port"}),
    Row("cgn_punch", "Carrier NAT: the punch",
        HouseSpec(outer="cgn"), HouseSpec(), {"outcome": "connected", "step": "punch", "kind": "stun"}),
    Row("cgn_own_forward", "Carrier NAT: a forward on that house's router doesn't help",
        HouseSpec(outer="cgn", forward="inner"), HouseSpec(nat="random"),
        {"outcome": "failed", "reason": "no_packets", "nat_a": "keeps_port", "nat_b": "changes_port",
         "offer_kinds": ("forward",)}),
    Row("cgn_friend_forward", "Carrier NAT: the friend's port forward works",
        HouseSpec(outer="cgn"), HouseSpec(nat="random", forward="inner"),
        {"outcome": "connected", "step": "dial", "kind": "forward"}),
    Row("two_routers_inner_only", "Two routers in a row: a forward on the inner one only doesn't help",
        HouseSpec(outer="isp_box", forward="inner"), HouseSpec(nat="random"),
        {"outcome": "failed", "reason": "no_packets", "nat_a": "keeps_port", "nat_b": "changes_port",
         "offer_kinds": ("forward",)}),
    Row("two_routers_both", "Two routers in a row: the forward on both works",
        HouseSpec(outer="isp_box", forward="both"), HouseSpec(nat="random"),
        {"outcome": "connected", "step": "dial_back", "kind": "forward"}),
    Row("udp_blocked", "UDP blocked outright",
        HouseSpec(nat="blocked"), HouseSpec(),
        {"outcome": "failed", "reason": "no_packets", "nat_a": "udp_blocked",
         "hint": "doesn't allow direct connections at all"}),
    Row("lookups_off", "Outside lookups off, no UPnP, no forward",
        HouseSpec(lookups=False), HouseSpec(),
        {"outcome": "failed", "reason": "no_packets", "nat_a": "unknown", "hint": "Asking outside servers is off"}),
]

NOT_SIMULATED = [
    ("Mac house before owner question 5 is settled",
     "a gate in core, not a network: direct.local_gate refuses with not_available (Python unit tests)"),
    ("UPnP / NAT-PMP talk with a real router",
     "no UPnP server runs in the lab; a UPnP mapping is simulated as a DNAT rule plus the router's answer "
     "filled into the report. upnpc/natpmpc parsing, map and read-back are unit tests (units.test.js)"),
    ("Carrier NAT and two-routers detection (the page's sentence)",
     "the helper detects them only from the router's UPnP 'external address'; the lab's connection "
     "outcomes for both are simulated, the labels are unit tests (nat.routerSituation)"),
    ("A router that keeps one mapping per port but changes the number ('one_mapping')",
     "Linux NAT keeps the port when it is free and picks a random one otherwise; it can't be told to map "
     "one port to another fixed number for every destination"),
]


async def probe(h: Helper, house: House) -> dict[str, Any]:
    """Core's direct_service.probe, minus the router: the STUN list from the
    house's settings, then the simulated UPnP answer when the row has one."""
    s = house.spec.settings()
    stun = [] if s.no_outside_lookups else [{"name": n, "port": p} for n, p in s.stun_list[:2]]
    report = await h.call("probe-nat", 60.0, stun=stun, router=False, map=False)
    if report.get("ev") != "nat-report":
        raise LabError(f"{h.name}: no NAT report: {report}")
    if house.spec.upnp:
        report.update(router="upnp", external=house.public, mapping_ok=True, external_port=PORT)
    return report


def kinds(cands) -> set[str]:
    return {dw.Kind(c.kind).name.lower() for c in cands}


def step_answer_problem(side: str, step: str, r: dict[str, Any]) -> str | None:
    """None when ``r`` is the helper's own result for an attempt step: the
    ``step`` event, connected or failed with no_packets (nothing got
    through). A timeout here, an error event (``failed``: a broken order,
    an unknown attempt) or another reason never counts as "no packets"."""
    if r.get("ev") != "step":
        return f"house {side}, {step}: {r.get('ev')} ({r.get('reason') or r.get('op')}), not the step's result"
    if not r.get("ok") and r.get("reason") != "no_packets":
        return f"house {side}, {step}: failed with {r.get('reason')}, not no_packets"
    return None


def build_row(row: Row, lab: Lab, index: int) -> tuple[House, House]:
    """The row's two houses (before any helper runs), and a check that each
    reaches the fake internet (ICMP, which even the UDP-blocked router lets
    through)."""
    lab.log(f"build: house a ({row.a.label()}), house b ({row.b.label()})")
    a = build_house(lab, f"{index}a", row.a, v6_site=f"{index}a")
    if row.same_network:
        b = build_house(lab, f"{index}b", row.b, v6_site=f"{index}b", router=a.routers[0],
                        home_ip="192.168.1.101")
        b.public = a.public
    else:
        b = build_house(lab, f"{index}b", row.b, v6_site=f"{index}b")
    for house in (a, b):
        if lab.ns(house.home, "ping", "-c", "1", "-W", "3", STUN[0][1], check=False).returncode != 0:
            raise LabError(f"{house.home} can't reach the fake internet")
        if house.spec.ipv6 and lab.ns(house.home, "ping", "-6", "-c", "1", "-W", "3", "2001:db8:ffff::1",
                                      check=False).returncode != 0:
            raise LabError(f"{house.home} can't reach the fake internet over IPv6")
    return a, b


async def run_row(row: Row, a: House, b: House, node: str, log) -> dict[str, Any]:
    got: dict[str, Any] = {"outcome": "lab_error", "steps": []}
    helpers: list[Helper] = []
    try:
        ha, hb = Helper(a, f"{row.id}/a", node, log), Helper(b, f"{row.id}/b", node, log)
        helpers = [ha, hb]
        for h in helpers:
            ready = await h.start()
            if not ready.get("bound"):
                raise LabError(f"{h.name}: the helper couldn't bind its port")

        # The initiator: prepare, probe, OFFER (core's run_test).
        attempt = secrets.token_bytes(16)
        pa = await ha.call("prepare", 10.0, attempt=attempt.hex())
        rep_a = await probe(ha, a)
        sa = a.spec.settings()
        mine = ds.candidates(rep_a, sa)
        pq_i = secrets.token_bytes(dw.PQ_HALF_SIZE)
        steps_a = (dw.STEPS_PUNCH if sa.punch else 0) | dw.STEPS_DIAL
        offer_bytes = dw.offer(attempt, dw.Offer(dw.Purpose.TEST, dr.TEST_BYTES, bytes.fromhex(pa["public_key"]),
                                                  bytes.fromhex(pa["token"]), steps_a, tuple(mine), pq_i))
        # "Tor": the friend's listener parses exactly these bytes.
        offer = dw.parse(offer_bytes).msg
        log(f"  OFFER from a: {[c.as_dict() for c in offer.candidates]}")

        # The responder: prepare, probe, ANSWER (core's _respond).
        pb = await hb.call("prepare", 10.0, attempt=attempt.hex())
        rep_b = await probe(hb, b)
        sb = b.spec.settings()
        theirs = ds.candidates(rep_b, sb)
        pq_r = secrets.token_bytes(dw.PQ_HALF_SIZE)
        steps_b = (dw.STEPS_PUNCH if sb.punch else 0) | dw.STEPS_DIAL
        ans = dw.parse(dw.answer(attempt, dw.Answer(True, None, 0, bytes.fromhex(pb["public_key"]),
                                                     bytes.fromhex(pb["token"]), steps_b, tuple(theirs),
                                                     pq_r))).msg
        log(f"  ANSWER from b: {[c.as_dict() for c in ans.candidates]}")
        got["nat_a"], got["nat_b"] = rep_a.get("nat"), rep_b.get("nat")
        got["labels"] = (f"a {rep_a.get('nat')} ({stun_why(rep_a)}), "
                         f"b {rep_b.get('nat')} ({stun_why(rep_b)})")
        got["offer_kinds"], got["answer_kinds"] = sorted(kinds(offer.candidates)), sorted(kinds(ans.candidates))
        psk = dw.direct_pq_psk(attempt, pq_i, pq_r).hex()  # both pq_halfs known: core sends psk

        order = dr.step_order(mine=kinds(mine), theirs=kinds(ans.candidates), punch_here=sa.punch,
                              punch_there=bool(ans.steps & dw.STEPS_PUNCH))
        log(f"  step order: {order}")
        connected = None
        for step in order:
            go = dw.parse(dw.go(attempt, dw.Go(STEP_CODES[step], 0))).msg
            delay = int(min(row.rtt / 2, 5.0) * 1000) if step == "punch" else 0  # as core's run_test

            async def responder(go=go):
                await asyncio.sleep(row.go_latency)  # the GO travelling over Tor
                return await hb.call("attempt", 40.0, attempt=attempt.hex(), initiator=False,
                                     remote_key=offer.key.hex(), remote_token=offer.token.hex(),
                                     remote=[c.as_dict() for c in offer.candidates], step=STEP_NAMES[go.step],
                                     delay_ms=go.delay_ms, psk=psk)

            ra, rb = await asyncio.gather(
                ha.call("attempt", 40.0, attempt=attempt.hex(), initiator=True, remote_key=ans.key.hex(),
                        remote_token=ans.token.hex(), remote=[c.as_dict() for c in ans.candidates], step=step,
                        delay_ms=delay, psk=psk),
                responder())
            got["steps"].append(f"{step}: a {'ok' if ra.get('ok') else ra.get('reason')}, "
                                f"b {'ok' if rb.get('ok') else rb.get('reason')}")
            problems = [x for x in (step_answer_problem("a", step, ra), step_answer_problem("b", step, rb)) if x]
            if problems:
                got.update(outcome="helper_error", error="; ".join(problems))
                return got
            if ra.get("ok") and rb.get("ok"):
                connected = (step, ra, rb)
                break
            if ra.get("ok") or rb.get("ok"):
                got["outcome"] = "half_connected"  # one side thinks it's connected: always wrong
                return got

        if connected is None:
            # core's own decision (run_test): the friend's STATUS carries its
            # NAT label as core encodes it, this house's report its own.
            peer = dw.Status(0, dw.Router.UNKNOWN, ds.nat_code(rep_b.get("nat")), dr.HELPER_VERSION)
            got.update(outcome="failed", reason=dw.REASON_CODES[ds.give_up_reason(peer, rep_a)])
        else:
            step, ra, rb = connected
            got.update(outcome="connected", step=step,
                       kind=rb.get("remote_kind") if step == "dial_back" else ra.get("remote_kind"),
                       pq=bool(ra.get("pq")) and bool(rb.get("pq")))
            ta, tb = await asyncio.gather(
                ha.call("test-transfer", 150.0, attempt=attempt.hex(), bytes=dr.TEST_BYTES),
                hb.call("test-transfer", 150.0, attempt=attempt.hex(), bytes=dr.TEST_BYTES))
            moved = all(t.get("ev") == "tested" and t.get("received") == dr.TEST_BYTES for t in (ta, tb))
            got["transfer"] = (f"{dr.TEST_BYTES // (1024 * 1024)} MiB each way, every chunk checked, "
                               f"{ta.get('ms')} ms" if moved else f"FAILED: a {ta}, b {tb}")
            got["transfer_ok"] = moved
        got["hint"] = dr.nat_sentence(nat=str(rep_a.get("nat") or "unknown"),
                                      carrier_nat=bool(rep_a.get("carrier_nat")),
                                      two_routers=bool(rep_a.get("two_routers")),
                                      lookups_off=sa.no_outside_lookups)
        for h in helpers:
            await h.call("cancel", 10.0, attempt=attempt.hex())
        return got
    except LabError as e:
        got["error"] = str(e)
        return got
    except Exception as e:  # noqa: BLE001 - a driver fault shows as this row's mismatch, not a crash
        got.update(outcome="driver_error", error=f"{type(e).__name__}: {e}")
        return got
    finally:
        log(f"  result: {json.dumps(got, default=str)}")
        for h in helpers:
            await h.stop()


def compare(row: Row, got: dict[str, Any]) -> list[str]:
    e = row.expect
    bad = []
    if got.get("outcome") != e["outcome"]:
        bad.append(f"outcome {got.get('outcome')}, expected {e['outcome']}")
    elif e["outcome"] == "connected":
        steps = e["step"] if isinstance(e["step"], tuple) else (e["step"],)
        if got.get("step") not in steps:
            bad.append(f"step {got.get('step')}, expected {' or '.join(steps)}")
        if got.get("kind") != e["kind"]:
            bad.append(f"address kind {got.get('kind')}, expected {e['kind']}")
        if not got.get("transfer_ok"):
            bad.append(f"transfer: {got.get('transfer')}")
        if not got.get("pq"):
            bad.append("the stream didn't mix in the post-quantum psk")
    elif got.get("reason") != e["reason"]:
        bad.append(f"reason {got.get('reason')}, expected {e['reason']}")
    for side in ("a", "b"):
        want = e.get(f"nat_{side}")
        if want and got.get(f"nat_{side}") != want:
            bad.append(f"house {side} NAT label {got.get(f'nat_{side}')}, expected {want}")
    for which in ("offer", "answer"):
        for kind in e.get(f"{which}_kinds", ()):
            if kind not in (got.get(f"{which}_kinds") or ()):
                bad.append(f"no {kind} address in the {which.upper()} ({got.get(f'{which}_kinds')})")
    if e.get("hint") and e["hint"] not in (got.get("hint") or ""):
        bad.append(f"page sentence {got.get('hint')!r}, expected one with {e['hint']!r}")
    return bad


def describe_expect(e: dict[str, Any]) -> str:
    if e["outcome"] == "connected":
        steps = e["step"] if isinstance(e["step"], tuple) else (e["step"],)
        return f"connected: {'/'.join(steps)} via {e['kind']}"
    return f"failed: {e['reason']}"


def describe_got(g: dict[str, Any]) -> str:
    if g.get("outcome") == "connected":
        return f"connected: {g.get('step')} via {g.get('kind')}"
    if g.get("outcome") == "failed":
        return f"failed: {g.get('reason')}"
    return f"{g.get('outcome')}{': ' + g['error'] if g.get('error') else ''}"


def dump_rules(lab: Lab, log) -> None:
    """After a mismatch: the row's routers' rules, with packet counters."""
    for name in lab.namespaces:
        if name.endswith("-r") or name.endswith("-o"):
            for tool in ("iptables-save", "ip6tables-save"):
                r = subprocess.run(["ip", "netns", "exec", name, tool, "-c"], capture_output=True, text=True)
                log(f"  {tool} -c in {name}:")
                for line in r.stdout.splitlines():
                    if line and not line.startswith("#"):
                        log(f"    {line}")


async def main_async(args) -> int:
    rows = ROWS if not args.only else [r for r in ROWS if r.id in set(args.only.split(","))]
    if not rows:
        say(f"no such rows; the rows are: {', '.join(r.id for r in ROWS)}")
        return 2
    lab = Lab()
    stun_proc = None
    stun_log: list[str] = []
    results: dict[str, tuple[dict[str, Any], list[str], list[str]]] = {}
    labs: dict[str, Lab] = {}
    logs: dict[str, list[str]] = {}
    houses: dict[str, tuple[House, House]] = {}
    started = time.monotonic()
    try:
        say("::group::cleaning up namespaces left by an earlier run")
        leftovers(lab)
        say("::endgroup::")
        say("::group::the fake internet")
        build_internet(lab)
        stun_proc = await asyncio.create_subprocess_exec(
            "ip", "netns", "exec", INET, args.node, str(STUN_JS), str(HELPER.parent),
            *[f"{ip}:{STUN_PORT}" for _, ip in STUN], stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT)

        async def read_stun():
            assert stun_proc and stun_proc.stdout
            async for raw in stun_proc.stdout:
                stun_log.append(raw.decode(errors="replace").rstrip())

        stun_reader = asyncio.create_task(read_stun())
        await asyncio.sleep(1.0)
        if stun_proc.returncode is not None:
            raise LabError("the fake STUN servers didn't start: " + " / ".join(stun_log))
        say("::endgroup::")

        # Every row's houses first, one after another (plain commands, before
        # any helper runs, so building never delays a running punch) ...
        say("::group::building every row's houses")
        for index, row in enumerate(rows, start=1):
            lines = []
            row_lab = Lab(log=lines.append)
            row_lab.links = index * 100  # veth and bridge-port names unique per row
            row_lab.public = index * 10  # public addresses 198.51.100.(10 * row + 1 ...)
            row_lab.v6_wan = index * 10
            labs[row.id] = row_lab
            logs[row.id] = lines
            try:
                houses[row.id] = build_row(row, row_lab, index)
                say(f"  {row.id}: built ({len(row_lab.namespaces)} namespaces)")
            except LabError as e:
                say(f"  {row.id}: the lab couldn't build it: {e}")
                results[row.id] = ({"outcome": "lab_error", "error": str(e)}, ["the lab couldn't build it"], lines)
        say("::endgroup::")

        # ... then the rows run, `--parallel` at a time.
        gate = asyncio.Semaphore(args.parallel)

        async def one(row: Row) -> None:
            async with gate:
                t0 = time.monotonic()
                a, b = houses[row.id]
                got = await run_row(row, a, b, args.node, logs[row.id].append)
                bad = compare(row, got)
                if bad:
                    dump_rules(labs[row.id], logs[row.id].append)
                got["seconds"] = round(time.monotonic() - t0, 1)
                results[row.id] = (got, bad, logs[row.id])
                say(f"{'ok      ' if not bad else 'MISMATCH'} {row.id} ({got['seconds']} s): {describe_got(got)}"
                    + (f"; NAT labels: {got['labels']}" if got.get("labels") else ""))

        await asyncio.gather(*(one(r) for r in rows if r.id in houses))
        stun_reader.cancel()
    finally:
        for row_lab in labs.values():
            row_lab.teardown()
        if stun_proc is not None and stun_proc.returncode is None:
            stun_proc.kill()
            await stun_proc.wait()
        lab.teardown()

    # ── the report ──
    for row in rows:
        got, bad, lines = results.get(row.id, ({"outcome": "not_run"}, ["not run"], []))
        say(f"::group::{'ok' if not bad else 'MISMATCH'}: {row.id}: the full log")
        for line in lines:
            say(line)
        say("::endgroup::")
    say("::group::the fake STUN servers' log (which public mapping each house got)")
    for line in stun_log:
        say(line)
    say("::endgroup::")

    table = [("row", "TRANSPORT.md 5", "house a / house b", "expected", "got", "")]
    for row in rows:
        got, bad, _ = results.get(row.id, ({"outcome": "not_run"}, ["not run"], []))
        table.append((row.id, row.section5, f"{row.a.label()} / {row.b.label()}", describe_expect(row.expect),
                      describe_got(got), "ok" if not bad else "MISMATCH"))
    widths = [max(len(r[i]) for r in table) for i in range(len(table[0]))]
    say("")
    say("The fast-transfer NAT matrix (house a starts the Test; each house's LAN address is 192.168.1.100)")
    for i, r in enumerate(table):
        say("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())
        if i == 0:
            say("  ".join("-" * w for w in widths))
    mismatches = [r for r in rows if results.get(r.id, (None, ["not run"]))[1]]
    for row in mismatches:
        say(f"  {row.id}: " + "; ".join(results.get(row.id, (None, ["not run"]))[1]))
    say("")
    say("Not simulated here (TRANSPORT.md 5 rows or parts of rows):")
    for what, why in NOT_SIMULATED:
        say(f"  - {what}: {why}")
    say(f"\n{len(rows) - len(mismatches)} of {len(rows)} rows as expected, in {time.monotonic() - started:.0f} s.")

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("### Fast transfer behind simulated NATs\n\n| " + " | ".join(table[0][:-1]) + " | |\n")
            f.write("|" + "---|" * len(table[0]) + "\n")
            for r in table[1:]:
                f.write("| " + " | ".join(c.replace("|", "/") for c in r) + " |\n")
            f.write("\nNot simulated: " + "; ".join(w for w, _ in NOT_SIMULATED) + ".\n")
    return 1 if mismatches else 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--node", default=shutil.which("node") or "node", help="the Node.js to run the helper with")
    p.add_argument("--parallel", type=int, default=3, help="rows at once (default 3: each row is two Node "
                   "helpers and its punch windows are timed, so a 4-CPU runner isn't packed)")
    p.add_argument("--only", default="", help="comma-separated row ids")
    args = p.parse_args()
    if sys.platform != "linux" or os.geteuid() != 0:
        say("this lab needs Linux and root (it makes network namespaces and iptables rules)")
        return 2
    for tool in ("ip", "iptables", "ip6tables", "iptables-save", "ping"):
        if shutil.which(tool) is None:
            say(f"{tool} is missing")
            return 2
    if not (REPO / "domovoi" / "fh_direct" / "node_modules").is_dir():
        say("run `npm ci --ignore-scripts` in domovoi/fh_direct first")
        return 2
    try:
        return asyncio.run(main_async(args))
    except LabError as e:
        say(f"the lab itself failed: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
