"""The house's real away listener, alone, for the Android app's DAC2 interop test.

    python -I away_dac2_house.py <repo root> [--rekey-frames N]

Runs ``domovoi.away.listener.AwayState`` (this checkout's code: the DAC1 and
DAC2 handshakes, the pins, REKEY / HOUSE_REKEY) on a loopback port with the
core's side stubbed: no database, no web app, no Tor, no real home folder.
Every forwarded request is answered with a small RESP at once. Talks JSON
lines: events go to stdout, commands come on stdin.

    stdout  {"event": "ready", "port": N, "house_pub": hex}
            {"event": <the listener's event>, ...}      (away, away_pq_pin, ...)
    stdin   {"cmd": "phones", "noise": hex, "device": "d", "pq_house": true, "pinned": false}
            {"cmd": "rekey_now"}     the next message the house sends rekeys first
            {"cmd": "quit"}
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path


def say(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
    sys.stdout.flush()


async def main(repo: str, rekey_frames: int | None) -> None:
    sys.path.insert(0, repo)
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    from domovoi.away import listener as al
    from domovoi.friend_houses import pq
    from domovoi.friend_houses.noise import public_bytes

    if rekey_frames is not None:
        pq.REKEY_FRAMES = rekey_frames
    if not pq.self_check(force=True):
        say({"event": "no_mlkem"})
        return
    folder = Path(tempfile.mkdtemp(prefix="away-dac2-"))
    key = X25519PrivateKey.generate()
    state: al.AwayState

    def emit(event: str, **fields: str) -> None:
        say({"event": event, **fields})
        if event == "away":
            req = json.loads(fields["request"])
            line = {"c": int(fields["conn"]), "r": int(fields["req"]), "k": "resp", "end": True,
                    "b": {"threads": [], "op": req.get("op"), "hybrid": fields.get("hybrid")}}
            asyncio.get_running_loop().call_soon(state.from_core, json.dumps(line).encode("ascii"))

    state = al.AwayState(folder, key, emit=emit, pq_ok=True)
    server = await asyncio.start_server(state.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    say({"event": "ready", "port": port, "house_pub": public_bytes(key).hex()})
    loop = asyncio.get_running_loop()
    n = 0
    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            break
        cmd = json.loads(line)
        if cmd["cmd"] == "phones":
            doc = {"on": True, "phones": {cmd["noise"]: cmd["device"]}, "pq_house": cmd["pq_house"],
                   "pq": [cmd["noise"]] if cmd["pinned"] else []}
            tmp = folder / f"phones.{n}.tmp"
            n += 1
            tmp.write_text(json.dumps(doc), encoding="utf-8")
            tmp.replace(folder / al.PHONES_FILE)  # a new inode each time: the listener rereads it
            say({"event": "phones_set"})
        elif cmd["cmd"] == "rekey_now":
            for conn in state.conns.values():
                conn.rekeyed_at = -1e9
            say({"event": "rekey_armed"})
        elif cmd["cmd"] == "quit":
            break
    server.close()


if __name__ == "__main__":
    frames = int(sys.argv[sys.argv.index("--rekey-frames") + 1]) if "--rekey-frames" in sys.argv else None
    asyncio.run(main(sys.argv[1], frames))
