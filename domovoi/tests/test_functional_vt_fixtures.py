"""vt.py builds ft.py's audiobook fixtures into its run home.

Needs ffmpeg on PATH (skipped otherwise); writes only under a pytest tmp dir.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path

import pytest

SUITE = Path(__file__).resolve().parents[2] / "tests" / "functional"


def _load(name: str, filename: str):
    sys.path.insert(0, str(SUITE))
    try:
        spec = importlib.util.spec_from_file_location(name, SUITE / filename)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(SUITE))


@pytest.fixture(scope="module")
def vt():
    return _load("vt_fixtures_probe", "vt.py")


def test_the_audiobooks_land_in_the_cores_audiobooks_dir(vt, tmp_path) -> None:
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    home = tmp_path / "home"
    got = vt.build_audiobook_fixtures(home)
    root = home / ".domovoi" / "audiobooks"
    assert got["count"] == 2
    assert (root / "The Hearth Spirit.m4b").is_file()
    assert sorted(p.name for p in (root / "Cellar Tales").glob("*.mp3")) == [
        "01 - Intro.mp3", "02 - Middle.mp3", "03 - End.mp3"]
    # The core is told to index exactly that folder.
    src = (SUITE / "vt.py").read_text(encoding="utf-8")
    assert '"AUDIOBOOKS_DIR": str(dom / "audiobooks")' in src


# --- warming the default room's player ------------------------------------------


async def _serve(handler):
    import websockets

    return await websockets.serve(handler, "127.0.0.1", 0)


def test_warm_room_says_hello_once_and_waits_for_the_player(vt) -> None:
    import asyncio
    import json

    seen: dict = {"hellos": [], "pong": False}
    statuses = iter([None, 404, 503, 200])
    asked: list[str] = []

    def queue_status(room: str):
        asked.append(room)
        return next(statuses)

    async def handler(ws):
        hello = json.loads(await ws.recv())
        seen["hellos"].append(hello)
        await ws.send(json.dumps({"type": "set_wake_word"}))
        await ws.send(json.dumps({"type": "ready", "features": []}))
        await ws.send(json.dumps({"type": "ping"}))
        try:
            async for msg in ws:
                if json.loads(msg).get("type") == "pong":
                    seen["pong"] = True
        except Exception:  # noqa: BLE001
            pass

    async def run():
        server = await _serve(handler)
        port = server.sockets[0].getsockname()[1]
        try:
            return await vt._warm_room("vt-sat", f"ws://127.0.0.1:{port}", 60, None,
                                       queue_status=queue_status, poll_interval=0.0)
        finally:
            server.close()
            await server.wait_closed()

    res = asyncio.run(run())
    assert res["ready"] and res["ok"] and res["status"] == 200, res
    assert asked == ["vt-sat"] * 4
    assert len(seen["hellos"]) == 1
    hello = seen["hellos"][0]
    assert hello["type"] == "hello" and hello["room_id"] == "vt-sat"
    assert "pairing_token" not in hello          # nothing gets paired
    assert seen["pong"]


def test_warm_room_reports_a_refusal_without_failing(vt) -> None:
    import asyncio
    import json

    async def handler(ws):
        await ws.recv()
        await ws.send(json.dumps({"type": "error", "reason": "pairing_rejected"}))
        await ws.close(code=1008)

    async def run():
        server = await _serve(handler)
        port = server.sockets[0].getsockname()[1]
        try:
            return await vt._warm_room("vt-sat", f"ws://127.0.0.1:{port}", 5, None,
                                       queue_status=lambda _r: 200)
        finally:
            server.close()
            await server.wait_closed()

    res = asyncio.run(run())
    assert not res["ok"] and not res["ready"]
    assert res.get("error")


def test_up_warms_the_scripted_satellite_room_by_default(vt) -> None:
    args = vt.build_parser().parse_args(["up"])
    assert args.warm_room == vt.DEFAULT_SAT_ROOM
    assert vt.build_parser().parse_args(["up", "--warm-room", ""]).warm_room == ""
