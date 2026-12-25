"""The Tor daemon's configuration, as Friend Houses wants it right now.

Friend Houses ("serverless messaging and friend system between households")
runs one C tor daemon per house. Core never talks to a control port (there
is none, so no stem, which is LGPL): it writes a config file and key files
into a folder the daemon shares, then reloads or restarts the daemon. This
module owns that folder and decides what the daemon should be doing.

The folder (``<config dir>/friend-houses/tor``), as the SERVING daemon
(``domovoi-tor``) sees it (it mounts ``data`` and ``run/listen`` only)::

    /var/lib/fh/torrc                       written here (no SOCKS port)
    /var/lib/fh/tor/                        tor's DataDirectory
    /var/lib/fh/hs-main/                    the house's onion (friends only), shard 0
    /var/lib/fh/hs-main/authorized_clients/ one <friend>.auth per friend on it
    /var/lib/fh/hs-main-N/                  shard N: another friends-only onion
    /var/lib/fh/hs-main-N/authorized_clients/ (N >= 1, made when every shard is full)
    /var/lib/fh/hs-pairing/                 the pairing onion (friend files)
    /var/lib/fh/hs-away/                    the away onion (phones: away chat)
    /var/lib/fh/hs-away/authorized_clients/ one <phone>.auth per enrolled phone
    /run/fh/listen/{main,pairing,away}.sock the listener's unix sockets
    /run/fh/listen/main-N.sock              shard N's socket (answers with shard N's hello)

and as the CLIENT daemon (``domovoi-fh-torclient``) sees it (it mounts
``data/client``, ``data/clientauth`` read-only and ``run/client``)::

    /var/lib/fh/torrc                       written here (data/client/torrc)
    /var/lib/fh/tor/                        its own DataDirectory
    /var/lib/fh/clientauth/                 one <friend>.auth_private per friend
    /run/fh/socks                           SOCKS, a unix socket (run/client/socks)

Rules learned in spike S1 (spike-s1/RESULTS.md, kept outside the repo):

* **An onion with no authorized clients is OPEN**, and adding the first
  client by reload to an onion Tor is already running doesn't close it
  straight away. So an onion is never named in the torrc before a client
  key is on disk for it: its keys are written first, then the torrc that
  names it (service._apply). The main onion coming or going (the house's
  first friend, or its last) is applied with a restart (:func:`plan_change`).
  A shard or the away onion coming is a reload: Tor has never run that
  onion, and it starts it with the keys already in place (Testing, retest 5
  step 3b: 0 keyless connections in 1,182 tries, while the wrong order
  leaked; design-notes 1.6.0/AWAY-RESTART-STALL.md, Security 2026-12-16).
  A reload keeps every other running onion's intro points and descriptor;
  a restart replaces them all, and clients then wait minutes for the new
  descriptor (retest 6: away chat up to 4 minutes).
* **A reload that changes the client list briefly makes the onion
  unreachable,** so reloads are batched by the caller, never per friend.
* **The pairing onion is meant to be open**: it exists only while a friend
  file is outstanding, and its listener checks the invite secret.

Shards (1.6.0, FRIEND-SHARDS): Tor keeps every authorized friend's key in the
descriptor of the onion they use, and the descriptor has a size cap, so a house
spreads its friends over several onions of its own, 64 each
(:data:`~domovoi.friend_houses.limits.SHARD_SIZE`). ``hs-main`` stays shard 0, so
nothing moves on upgrade; shards 1, 2, ... are ``hs-main-1``, ``hs-main-2``,
each with its own onion key, its own ``authorized_clients`` and its own unix
socket. The same S1 rules hold for each: a shard with no authorized client is
never named in the torrc (it would be open), so a shard is configured only
while a friend is on it. A shard coming or going is a reload (keys first
when it comes, the torrc first when it goes); its folder and key stay on
disk, so the same address comes back when it is used again.
Tor's reload is one signal for the whole process, so reloads can't be
per-shard; what is per shard is the digest of each shard's client folder,
which says which shards a reload is for (:meth:`TorFolder.shard_digests`).

Away chat (1.5.0) adds a third onion, ``hs-away``, for the household's own
phones (domovoi/away/). The same S1 rules apply to it: it isn't configured
until the first phone has enrolled (an onion with no clients is open). It
comes and goes by reload: coming, the phones' keys, then the torrc, then the
reload; going, the torrc without it, then the keys, then the reload. Later
client changes ride the batched reloads. The away listener is the gate
either way: it reads phones.json (written before any of this) before every
handshake and on every frame, so a phone removed is refused at once even
while a reload waits. It
has its own ``authorized_clients``, so a friend's key can never reach the
phones' endpoint and a phone's can never reach friend messaging. Tor runs
for it alone when there's nothing else to do; the internet answer "never"
or "Chat from away" turned off removes it.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from domovoi.friend_houses import identity as fid
from domovoi.friend_houses.noise import public_bytes

# Paths inside the daemon's container.
DATA_MOUNT = "/var/lib/fh"
RUN_MOUNT = "/run/fh"
SOCKS_NAME = "socks"
MAIN_SOCKET = "main.sock"
PAIRING_SOCKET = "pairing.sock"
AWAY_SOCKET = "away.sock"
# The listener's sockets live in a folder of their own under the run
# folder: the listener's container mounts only that one, never the folder
# with Tor's SOCKS socket (audit R6 FH-12).
LISTEN_DIR = "listen"
# 1.6.0 (R8M-STRANGER-2, owner: "B in 1.6.0"): two Tor daemons. The
# SERVING one runs this house's onions and has no SOCKS port; it mounts the
# listener's socket folder and nothing else of the run folder. The CLIENT
# one dials friends: SOCKS and the keys this house holds for friends' onions,
# no onion of its own, and it never mounts the listener's folder. So nothing
# the listener can place in the folder it writes (a link, say) can lead the
# serving Tor to a SOCKS socket: there is none in its view. The client's
# files live under ``data/client`` and ``run/client``.
CLIENT_DIR = "client"

_FRIEND_ID = re.compile(r"^[a-z0-9]{1,32}\Z")
_SHARD_DIR = re.compile(r"^hs-main-([1-9][0-9]{0,2})\Z")
SHARD_MAX = 999  # keeps the folder names short; the friend limit stops below it (limits.HARD_MAX_FRIENDS)


def shard_dir(shard: int) -> str:
    """The HiddenServiceDir name of a shard: ``hs-main`` for 0, then ``hs-main-N``."""
    _check_shard(shard)
    return "hs-main" if shard == 0 else f"hs-main-{shard}"


def shard_socket_name(shard: int) -> str:
    """The listener socket file of a shard: ``main.sock`` for 0, then ``main-N.sock``."""
    _check_shard(shard)
    return MAIN_SOCKET if shard == 0 else f"main-{shard}.sock"


def _check_shard(shard: int) -> None:
    if not isinstance(shard, int) or isinstance(shard, bool) or not 0 <= shard <= SHARD_MAX:
        raise ValueError("a shard is a whole number from 0 up")


@dataclass(frozen=True)
class Wanted:
    """What the daemon should be doing. ``run`` False: stopped."""

    run: bool
    main_onion: bool
    pairing_onion: bool
    disguise: tuple[str, ...] = ()  # torrc lines for bridges, when switched on
    away_onion: bool = False        # away chat's onion (phones), 1.5.0
    # Tor runs only to deliver a removal notice to a house this one removed:
    # outbound, no onion of this house's own (R8-FHCORE-1).
    outbound: bool = False
    # The friends' onions to configure: the shards (0, 1, ...) that have at
    # least one authorized friend. Empty unless ``main_onion``.
    shards: tuple[int, ...] = ()


def wanted(*, enabled: bool, internet_policy: str, friends: int, open_invites: int,
           disguise: tuple[str, ...] = (), away_on: bool = False, away_phones: int = 0,
           outbound_only: int = 0, shards: tuple[int, ...] | None = None) -> Wanted:
    """The daemon runs only when the internet answer isn't "never" and
    there's something to do. For Friend Houses: an admin turned it on, and
    there's a friend to reach or be reached by, or a friend file waiting to
    be used. For away chat: "Chat from away" is on and at least one phone
    has enrolled (it needs no friends, and not Friend Houses either).
    Otherwise it is stopped: not idle, stopped (threat-model finding 26).

    ``friends`` counts only houses that hold an authorized-client key here.
    ``outbound_only`` counts removed houses whose goodbye is still pending:
    they have no key, so they never make the main onion wanted (it would be
    open), but Tor still runs outbound to deliver the notice (R8-FHCORE-1).
    ``shards``: the shards that hold at least one such friend (default: just
    shard 0, a house with one address)."""
    if internet_policy == "never":
        return Wanted(False, False, False)
    main = enabled and friends > 0
    pairing = enabled and open_invites > 0
    away = away_on and away_phones > 0
    outbound = enabled and outbound_only > 0
    if not (main or pairing or away or outbound):
        return Wanted(False, False, False)
    chosen = tuple(sorted(set(shards))) if shards else (0,)
    return Wanted(True, main, pairing, disguise if (main or pairing or outbound) else (), away, outbound,
                  chosen if main else ())


def render_client_torrc(w: Wanted) -> str:
    """The CLIENT Tor's config: SOCKS (onions only) and the keys this house
    holds for its friends' onions; no onion of its own. Its container mounts
    ``data/client`` as :data:`DATA_MOUNT`, ``data/clientauth`` read-only
    under it, and ``run/client`` as :data:`RUN_MOUNT`."""
    lines = [
        "# Written by Domovoi (Friend Houses). Changes here are overwritten.",
        f"DataDirectory {DATA_MOUNT}/tor",
        # Onions only: the SOCKS port can't be used to reach the clear web
        # (audit R6 FH-12). ExtendedErrors: an onion that won't have our key
        # or has no descriptor says so (0xF0-0xF7), where it otherwise
        # answers "general failure" like our own trouble does.
        f"SocksPort unix:{RUN_MOUNT}/{SOCKS_NAME} OnionTrafficOnly ExtendedErrors",
        f"ClientOnionAuthDir {DATA_MOUNT}/clientauth",
        "AvoidDiskWrites 1",
        "Log notice stdout",
    ]
    lines += list(w.disguise)
    return "\n".join(lines) + "\n"


def render_torrc(w: Wanted) -> str:
    """The SERVING Tor's config: this house's onions, and no SOCKS port at
    all (R8M-STRANGER-2: the listener's folder is in its view)."""
    lines = [
        "# Written by Domovoi (Friend Houses). Changes here are overwritten.",
        f"DataDirectory {DATA_MOUNT}/tor",
        "SocksPort 0",
        "AvoidDiskWrites 1",
        "Log notice stdout",
    ]
    if rend_info_log():
        lines.append(REND_INFO_LOG_LINE)   # test houses only (warn_if_test_rend_log)
    if w.main_onion:
        # One onion per shard, each with its own folder (key and clients) and
        # its own socket. No HiddenServiceNumIntroductionPoints line: Tor's
        # default of 3 is what the 64-per-shard size assumes (limits.py).
        for shard in w.shards or (0,):
            lines += [
                f"HiddenServiceDir {DATA_MOUNT}/{shard_dir(shard)}",
                f"HiddenServicePort 80 unix:{RUN_MOUNT}/{LISTEN_DIR}/{shard_socket_name(shard)}",
            ]
    if w.pairing_onion:
        lines += [
            f"HiddenServiceDir {DATA_MOUNT}/hs-pairing",
            f"HiddenServicePort 80 unix:{RUN_MOUNT}/{LISTEN_DIR}/{PAIRING_SOCKET}",
        ]
    if w.away_onion:
        lines += [
            f"HiddenServiceDir {DATA_MOUNT}/hs-away",
            f"HiddenServicePort 80 unix:{RUN_MOUNT}/{LISTEN_DIR}/{AWAY_SOCKET}",
        ]
    lines += list(w.disguise)
    return "\n".join(lines) + "\n"


def plan_change(before: Wanted | None, after: Wanted) -> str:
    """How to get the daemon from ``before`` to ``after``: ``"none"``,
    ``"stop"``, ``"start"``, ``"reload"`` or ``"restart"`` (the main onion
    coming or going, or the bridges changing: see the module doc)."""
    if not after.run:
        return "stop" if before is not None and before.run else "none"
    if before is None or not before.run:
        return "start"
    # The main onion coming or going (the first friend, or the last) and the
    # bridges changing are a restart: both are rare and a person's doing.
    if before.main_onion != after.main_onion or before.disguise != after.disguise:
        return "restart"
    # Everything else is a reload, which keeps every running onion's intro
    # points and descriptor (a restart replaces them all: retest 4, friends
    # on other addresses up to two minutes; retest 6, away chat up to four):
    # - a shard or the away onion COMING: Tor has never run it, and
    #   service._apply writes its client keys before the torrc that names
    #   it, and refuses to write that torrc with none on disk. So Tor starts
    #   it with its clients already in place, never open (S1; retest 5 step
    #   3b proved the order on real Tor, and the wrong order leaking).
    #   What a reload must never do, adding the first client to an onion Tor
    #   is ALREADY running, can't happen: an onion is only ever named once
    #   it has a client, and goes when its last does.
    # - a shard or the away onion GOING: _apply writes the torrc without it
    #   first, then takes its keys out; an onion taken out of the config
    #   can't be left open. The away listener refuses a removed phone at once
    #   (phones.json), whenever the reload lands.
    # - the pairing onion, open on purpose (Testing r23).
    return "reload"


REND_INFO_LOG_ENV = "DOMOVOI_FH_TOR_REND_INFO_LOG_FOR_TESTS"
#: The one line the switch adds to the SERVING Tor's torrc: its onion-service
#: messages at info level (when a descriptor is uploaded). Fixed text;
#: nothing of the variable is written. Never the client Tor's (that would
#: log which friends this house dials and when).
REND_INFO_LOG_LINE = "Log [rend]info stdout"


def rend_info_log() -> bool:
    """For throwaway test houses only (retest 7: when a restarted serving Tor
    uploads its descriptor). The core process's environment only; only "1"
    turns it on."""
    return os.environ.get(REND_INFO_LOG_ENV, "").strip() == "1"


def warn_if_test_rend_log() -> bool:
    """A WARNING when the test-only log switch is set. True when it warned."""
    if not rend_info_log():
        return False
    import logging

    logging.getLogger(__name__).warning(
        "Friend Houses: %s is set: the house's Tor logs every inbound connection to its addresses, "
        "with times and the relays it came through, which a house never keeps. It is only for test "
        "houses. Unset it on a house that is in use.", REND_INFO_LOG_ENV)
    return True


def restart_roles(before: Wanted | None, after: Wanted) -> tuple[str, ...]:
    """Which of the two daemons a ``restart`` is for: the serving one for the
    main onion coming or going (the client's circuits and its friends'
    descriptors stay), both when the bridges changed (both reach the Tor
    network through them) or nothing ran before."""
    if before is None or not before.run or before.disguise != after.disguise:
        return ("serve", "client")
    return ("serve",)


warn_if_test_rend_log()


# ─── key files ────────────────────────────────────────────────────────────


def tor_b32(raw: bytes) -> str:
    """Tor's encoding for client-authorization keys: unpadded base32."""
    return base64.b32encode(raw).decode("ascii").rstrip("=")


@dataclass(frozen=True)
class ReachKey:
    """A client-authorization key pair: the house that is reached keeps the
    public half in its ``authorized_clients``; the friend holds the private
    half to fetch the descriptor."""

    private: bytes
    public: bytes

    @classmethod
    def generate(cls) -> ReachKey:
        key = X25519PrivateKey.generate()
        return cls(key.private_bytes_raw(), public_bytes(key))


class TorFolder:
    """The folder core shares with the daemon. All writes are atomic and
    private (0600 files, 0700 folders); the daemon runs as the same user."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.data = root / "data"
        self.run = root / "run"

    @classmethod
    def default(cls) -> TorFolder:
        from domovoi.admin_auth import CONFIG_DIR

        return cls(CONFIG_DIR / "friend-houses" / "tor")

    def ensure(self) -> None:
        # Every level gets 0700 itself: tor refuses an onion folder that is
        # group- or world-readable, and mkdir(parents=True) would leave the
        # parents at the umask's mode.
        for d in (self.root, self.data, self.data / "tor", self.data / "clientauth",
                  self.data / "hs-main", self.data / "hs-main" / "authorized_clients",
                  self.data / "hs-pairing", self.data / "hs-away",
                  self.data / "hs-away" / "authorized_clients", self.run, self.listen,
                  # The client Tor's own (R8M-STRANGER-2): its config and data,
                  # the mount point of the friends' keys, and its SOCKS folder.
                  self.client_data, self.client_data / "tor", self.client_data / "clientauth",
                  self.client_run):
            d.mkdir(parents=True, exist_ok=True)
            _chmod(d, 0o700)
        for n in self.shards_on_disk() - {0}:  # shards made before: still 0700
            self.ensure_shard(n)

    @property
    def client_data(self) -> Path:
        """The client Tor's own folder: its torrc and its DataDirectory."""
        return self.data / CLIENT_DIR

    @property
    def client_run(self) -> Path:
        """The client Tor's run folder: its SOCKS socket, and nothing else."""
        return self.run / CLIENT_DIR

    @property
    def socks_path(self) -> Path:
        return self.client_run / SOCKS_NAME

    @property
    def listen(self) -> Path:
        """The listener's socket folder (its container mounts only this)."""
        return self.run / LISTEN_DIR

    @property
    def main_socket(self) -> Path:
        return self.listen / MAIN_SOCKET

    @property
    def pairing_socket(self) -> Path:
        return self.listen / PAIRING_SOCKET

    @property
    def away_socket(self) -> Path:
        return self.listen / AWAY_SOCKET

    def write_torrc(self, w: Wanted) -> None:
        """Both daemons' configs: the serving one's and the client one's."""
        _write_private(self.client_data / "torrc", render_client_torrc(w))
        _write_private(self.data / "torrc", render_torrc(w))

    def _clients(self, shard: int) -> Path:
        return self.data / shard_dir(shard) / "authorized_clients"

    def ensure_shard(self, shard: int) -> None:
        """A shard's folders (0700), made before its first client key."""
        for d in (self.data / shard_dir(shard), self._clients(shard)):
            d.mkdir(parents=True, exist_ok=True)
            _chmod(d, 0o700)

    def shard_socket_path(self, shard: int) -> Path:
        return self.listen / shard_socket_name(shard)

    def shards_on_disk(self) -> set[int]:
        """The shards that have a folder (shard 0 always counts)."""
        found = {0}
        if self.data.is_dir():
            for p in self.data.iterdir():
                m = _SHARD_DIR.match(p.name)
                if m and p.is_dir():
                    found.add(int(m.group(1)))
        return found

    def authorize(self, friend_id: str, reach_public: bytes, shard: int) -> None:
        """Let a friend fetch the descriptor of the shard it is on (and of
        no other: its key never goes in another shard's folder)."""
        _check_id(friend_id)
        self.ensure_shard(shard)
        _write_if_changed(
            self._clients(shard) / f"{friend_id}.auth",
            f"descriptor:x25519:{tor_b32(reach_public)}\n",
        )

    def deauthorize(self, friend_id: str, shard: int) -> None:
        _check_id(friend_id)
        (self._clients(shard) / f"{friend_id}.auth").unlink(missing_ok=True)

    def authorized(self, shard: int | None = None) -> set[str]:
        """The friend ids that hold a key on ``shard``, or on any shard."""
        if shard is not None:
            return _friend_stems(self._clients(shard), "*.auth")
        out: set[str] = set()
        for n in self.shards_on_disk():
            out |= _friend_stems(self._clients(n), "*.auth")
        return out

    def authorized_by_shard(self) -> dict[int, set[str]]:
        return {n: _friend_stems(self._clients(n), "*.auth") for n in sorted(self.shards_on_disk())}

    # Away chat's phones: their own folder, never hs-main's.

    def authorize_phone(self, phone_id: str, tor_auth_pub: str) -> None:
        """Let an enrolled phone fetch the away onion's descriptor.
        ``tor_auth_pub`` is the phone's key as it sent it (52 characters of
        base32; :func:`domovoi.away.store.tor_auth_raw` checked it)."""
        _check_id(phone_id)
        line = f"descriptor:x25519:{tor_auth_pub}\n"
        path = self.data / "hs-away" / "authorized_clients" / f"{phone_id}.auth"
        try:
            if path.read_text(encoding="ascii") == line:
                return
        except OSError:
            pass
        _write_private(path, line)

    def deauthorize_phone(self, phone_id: str) -> None:
        _check_id(phone_id)
        (self.data / "hs-away" / "authorized_clients" / f"{phone_id}.auth").unlink(missing_ok=True)

    def phones_authorized(self) -> set[str]:
        return _friend_stems(self.data / "hs-away" / "authorized_clients", "*.auth")

    def hold_key_for(self, friend_id: str, onion_key: bytes, reach_private: bytes) -> None:
        """Keep the key this house uses to reach a friend's onion."""
        _check_id(friend_id)
        address = fid.onion_address(onion_key)[: -len(".onion")]
        _write_if_changed(
            self.data / "clientauth" / f"{friend_id}.auth_private",
            f"{address}:descriptor:x25519:{tor_b32(reach_private)}\n",
        )

    def drop_key_for(self, friend_id: str) -> None:
        _check_id(friend_id)
        (self.data / "clientauth" / f"{friend_id}.auth_private").unlink(missing_ok=True)

    def held(self) -> set[str]:
        folder = self.data / "clientauth"
        return _friend_stems(folder, "*.auth_private")

    def shard_onion(self, shard: int) -> bytes | None:
        """A shard's onion key (its ``hostname``), or None before Tor made one."""
        return self.onion_key(shard_dir(shard))

    def onion_key(self, service: str = "hs-main") -> bytes | None:
        """This house's onion key as tor wrote it (``hostname``), or None
        before the daemon has made one."""
        try:
            text = (self.data / service / "hostname").read_text(encoding="ascii")
        except OSError:
            return None
        return fid.parse_onion(text.strip())

    # What Tor was last given (review R7-AWAY-3/-5). The digest covers every
    # file a reload or restart makes Tor read that core writes: the torrc,
    # the client keys of both onions, the keys this house holds for its
    # friends, and the away onion's own key. It is kept beside the data
    # folder (never inside it: the Tor container mounts only data/ and
    # run/), and written only after a start, restart or reload worked, so
    # a core that comes back to a Tor still running knows whether that Tor
    # already has exactly what is on disk.

    APPLIED_NAME = "applied-config.sha256"

    def config_digest(self) -> str:
        h = hashlib.sha256()
        files = [self.data / "torrc", self.client_data / "torrc",
                 self.data / "hs-away" / "hs_ed25519_secret_key"]
        folders = [(self._clients(n), "*.auth") for n in sorted(self.shards_on_disk())]
        for folder, pattern in (*folders,
                                (self.data / "hs-away" / "authorized_clients", "*.auth"),
                                (self.data / "clientauth", "*.auth_private")):
            if folder.is_dir():
                files += sorted(folder.glob(pattern))
        for path in files:
            try:
                body = path.read_bytes()
            except OSError:
                body = None
            name = path.relative_to(self.data).as_posix().encode("utf-8")
            h.update(len(name).to_bytes(4, "big") + name)
            h.update(b"\x00" if body is None else b"\x01" + len(body).to_bytes(8, "big") + body)
        return h.hexdigest()

    def role_digests(self) -> dict[str, str]:
        """What each of the two Tors reads, digested apart: ``serve`` (its
        torrc, its onions' clients, the away onion's key) and ``client``
        (its torrc, the keys this house holds for friends' onions). A
        reload goes only to the one whose files changed: a friend's new
        address reloads the client and leaves this house's onions alone,
        a friend added or removed reloads the serving one and leaves the
        calls in flight alone (item 10, R8M-STRANGER-2)."""
        serve = [self.data / "torrc", self.data / "hs-away" / "hs_ed25519_secret_key"]
        for folder, pattern in (*[(self._clients(n), "*.auth") for n in sorted(self.shards_on_disk())],
                                (self.data / "hs-away" / "authorized_clients", "*.auth")):
            if folder.is_dir():
                serve += sorted(folder.glob(pattern))
        client = [self.client_data / "torrc"]
        if (self.data / "clientauth").is_dir():
            client += sorted((self.data / "clientauth").glob("*.auth_private"))
        return {"serve": self._digest_of(serve), "client": self._digest_of(client)}

    def _digest_of(self, files: list[Path]) -> str:
        h = hashlib.sha256()
        for path in files:
            try:
                body = path.read_bytes()
            except OSError:
                body = None
            name = path.relative_to(self.data).as_posix().encode("utf-8")
            h.update(len(name).to_bytes(4, "big") + name)
            h.update(b"\x00" if body is None else b"\x01" + len(body).to_bytes(8, "big") + body)
        return h.hexdigest()

    def shard_digests(self) -> dict[int, str]:
        """One digest per shard of the client keys it holds. Tor reloads
        for the whole process, but this says which shards a reload is for:
        a change to shard 1's clients leaves shard 0's digest as it was."""
        out: dict[int, str] = {}
        for n in sorted(self.shards_on_disk()):
            h = hashlib.sha256()
            for path in sorted(self._clients(n).glob("*.auth")) if self._clients(n).is_dir() else []:
                try:
                    body = path.read_bytes()
                except OSError:
                    continue
                h.update(path.name.encode("utf-8") + b"\x00" + body)
            out[n] = h.hexdigest()
        return out

    def applied_digest(self) -> str | None:
        try:
            text = (self.root / self.APPLIED_NAME).read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError):
            return None
        return text if re.fullmatch(r"[0-9a-f]{64}\Z", text) else None

    def set_applied(self, digest: str | None) -> None:
        """Record what Tor now has (None: Tor isn't running our config)."""
        path = self.root / self.APPLIED_NAME
        if digest is None:
            path.unlink(missing_ok=True)
        else:
            _write_private(path, digest + "\n")

    def forget_onion(self, service: str) -> None:
        """Delete an onion's keys so the next start makes a new address (the
        pairing onion when no friend file is left; the main onion on block)."""
        folder = self.data / service
        for name in ("hostname", "hs_ed25519_secret_key", "hs_ed25519_public_key"):
            (folder / name).unlink(missing_ok=True)


def _friend_stems(folder: Path, pattern: str) -> set[str]:
    """The friend ids with a key file in ``folder``. A name that isn't one
    of ours is ignored, so a stray file can't stop a reconcile."""
    if not folder.is_dir():
        return set()
    return {p.stem for p in folder.glob(pattern) if _FRIEND_ID.match(p.stem)}


def _check_id(friend_id: str) -> None:
    if not _FRIEND_ID.match(friend_id):
        raise ValueError("a friend id is 1-32 lowercase letters and digits")


def _chmod(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:  # pragma: no cover — Windows dev boxes
        pass


def _write_if_changed(path: Path, text: str) -> None:
    """:func:`_write_private`, unless the file already says exactly this
    (the key folders are synced twice per reconcile, and a reload is only
    wanted when something changed)."""
    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except (OSError, UnicodeDecodeError):
        pass
    _write_private(path, text)


def _write_private(path: Path, text: str | bytes) -> None:
    """Atomic 0600 write. The folder is shared with the daemon's container,
    so the temp file gets a fresh random name and is created exclusively,
    never through an existing name or a link."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        try:
            os.write(fd, text.encode("utf-8") if isinstance(text, str) else text)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
