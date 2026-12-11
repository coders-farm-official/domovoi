"""The house's REAL DAC2 answerer, on loopback, for the iPhone's interop test.

    python ios/scripts/away_pq_house.py /tmp/away-pq.json        # from the repo root

then, while it runs, in the Simulator's test run (the path goes through
``TEST_RUNNER_``, which xcodebuild strips):

    TEST_RUNNER_AWAY_PQ_CONFIG=/tmp/away-pq.json xcodebuild test ... \
        -only-testing:DomovoiKitTests/AwayPqInteropTests

This is ``domovoi/away/listener.py`` from this checkout, unchanged: no
database, no core, no Tor (the phone reaches it with the DEBUG-only direct
transport). It answers DAC2 (``pq_house`` true, its own ML-KEM start-up
check passed), pins phones, refuses DAC1 from a pinned phone, and handles
REKEY / HOUSE_REKEY. It never touches a real house: everything here is minted
for the run (two phone keys, one pinned from the start), written to the
config file, and gone with it.

It stops when ``<config>.done`` appears, or after thirty minutes. The
listener's events (what a house would hand its core) go to
``<config>.events``, one JSON object a line: ``away_pq_pin`` is the house
pinning a phone.

``AWAY_PQ_REKEY_FRAMES`` (default 5) makes the house rekey its own sending
direction every that many frames, so a short test sees HOUSE_REKEY.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

# This checkout's core, not whichever one pip installed editable.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives import serialization

from domovoi.away import listener as al
from domovoi.friend_houses import pq
from domovoi.friend_houses.noise import public_bytes


def raw_private(key: X25519PrivateKey) -> bytes:
    return key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                             serialization.NoEncryption())


async def main(config_path: Path) -> None:
    if not pq.self_check(force=True):
        raise SystemExit("this Python can't do ML-KEM-768: nothing to interoperate with")
    pq.REKEY_FRAMES = int(os.environ.get("AWAY_PQ_REKEY_FRAMES", "5"))
    done = Path(str(config_path) + ".done")
    events_path = Path(str(config_path) + ".events")
    for f in (done, events_path):
        f.unlink(missing_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="away-pq-house-"))
    house = X25519PrivateKey.generate()
    fresh, pinned = X25519PrivateKey.generate(), X25519PrivateKey.generate()

    phones_path = folder / al.PHONES_FILE

    def emit(event: str, **fields: str) -> None:
        with events_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"event": event, **fields}) + "\n")
        if event == "away_pq_pin":
            # What the core does with the report: the phone is pinned from now
            # on (``"pq"`` in phones.json), and DAC1 from it is refused.
            doc = json.loads(phones_path.read_text(encoding="utf-8"))
            if fields["noise"] not in doc["pq"]:
                doc["pq"].append(fields["noise"])
                phones_path.write_text(json.dumps(doc), encoding="utf-8")

    state = al.AwayState(folder, house, emit=emit)
    state.pq_ok = True
    phones_path.write_text(json.dumps({
        "on": True,
        "phones": {public_bytes(fresh).hex(): "phone-fresh", public_bytes(pinned).hex(): "phone-pinned"},
        "pq_house": True,
        "pq": [public_bytes(pinned).hex()],
    }), encoding="utf-8")
    server = await asyncio.start_server(state.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    config_path.write_text(json.dumps({
        "port": port,
        "house_public_hex": public_bytes(house).hex(),
        "fresh_private_hex": raw_private(fresh).hex(),
        "pinned_private_hex": raw_private(pinned).hex(),
        "rekey_frames": pq.REKEY_FRAMES,
    }), encoding="utf-8")
    print(f"away pq house ready: listener :{port}, config {config_path}", flush=True)
    try:
        for _ in range(18000):
            if done.exists():
                break
            await asyncio.sleep(0.1)
    finally:
        server.close()
        for conn in list(state.conns.values()):
            conn.close()
            conn.writer.close()
        config_path.unlink(missing_ok=True)
        print("away pq house: done", flush=True)


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
