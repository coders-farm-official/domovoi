"""File work on the routes that are polled is done off the event loop.

Incident 2026-12-02: the core's event loop stopped for 28 s while the
disk was saturated, every satellite's socket missed its pings and every
room dropped at once. The loop watchdog's earlier stacks on that house
(2026-11-30) had the loop thread inside a plain file call each time: the
tray poll's ``tray.json`` write twice, the sounds manifest's serial store
once. Under heavy disk pressure one such call can take seconds; on the
loop it stops everything else. And every satellite then reconnects at
once and asks for its manifests, each of which hashed files on the loop.

Each test records whether the file work ran with an event loop running
in its thread (it must not).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient

from domovoi import main, satellite_payload, server_identity, windows_side
from domovoi.main import app as core_app


def _on_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _recording(fn, seen: list[bool]):
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        seen.append(_on_loop())
        return fn(*args, **kwargs)
    return wrapped


def test_the_trays_poll_writes_tray_json_off_the_loop(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(windows_side, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(windows_side, "_TRAY", {})
    seen: list[bool] = []
    monkeypatch.setattr(windows_side, "_write_json", _recording(windows_side._write_json, seen))

    async def state() -> dict:
        return {}

    monkeypatch.setattr(windows_side, "tray_state", state)
    client = TestClient(core_app, base_url="http://127.0.0.1:6370", client=("127.0.0.1", 50123),
                        headers={"X-Requested-With": "DomovoiTray"})
    r = client.get("/v1/windows/update", params={"tray": "1.0.0"})
    assert r.status_code == 200
    assert seen == [False]
    assert (tmp_path / "tray.json").is_file()


def test_two_polls_at_once_write_tray_json_once(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(windows_side, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(windows_side, "_TRAY", {})
    writes: list[str] = []
    real = windows_side._write_json
    monkeypatch.setattr(windows_side, "_write_json",
                        lambda name, value: (writes.append(name), real(name, value)))

    async def both() -> None:
        await asyncio.gather(
            asyncio.to_thread(windows_side.note_tray, "1.0.0"),
            asyncio.to_thread(windows_side.note_tray, "1.0.0"),
        )

    asyncio.run(both())
    assert writes == ["tray.json"]


@pytest.mark.asyncio
async def test_the_sounds_manifest_hashes_off_the_loop(tmp_path, monkeypatch) -> None:
    (tmp_path / "greetings").mkdir()
    (tmp_path / "greetings" / "hello.mp3").write_bytes(b"ID3 clip")

    async def root(voice):
        return tmp_path

    monkeypatch.setattr(main, "_resolve_voice_root", root)
    seen: list[bool] = []
    monkeypatch.setattr(main, "_sounds_manifest_sync", _recording(main._sounds_manifest_sync, seen))
    manifest = await main.sounds_manifest(None)
    assert list(manifest) == ["greetings/hello.mp3"]
    assert seen == [False]


@pytest.mark.asyncio
async def test_the_satellite_code_manifest_hashes_off_the_loop(tmp_path, monkeypatch) -> None:
    (tmp_path / "client.py").write_text("x = 1\n", encoding="utf-8")

    async def unfrozen(*a, **k):
        return None

    monkeypatch.setattr(main.container_freeze, "require_unfrozen", unfrozen)
    monkeypatch.setattr(main, "SATELLITE_CODE_DIR", tmp_path)
    seen: list[bool] = []
    monkeypatch.setattr(main, "_satellite_code_manifest_sync",
                        _recording(main._satellite_code_manifest_sync, seen))
    manifest = await main.satellite_code_manifest()
    assert "client.py" in manifest
    assert seen == [False]


@pytest.mark.asyncio
async def test_the_wake_models_manifest_hashes_off_the_loop(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(main.settings, "wake_models_dir", str(tmp_path))
    seen: list[bool] = []
    monkeypatch.setattr(main, "_wake_models_manifest_sync",
                        _recording(main._wake_models_manifest_sync, seen))
    assert await main.wake_models_manifest() == {}
    assert seen == [False]


@pytest.mark.asyncio
async def test_the_plugin_payload_hashes_off_the_loop(tmp_path, monkeypatch) -> None:
    f = tmp_path / "install.sh"
    f.write_text("true\n", encoding="utf-8")
    decl = {"apt_packages": [], "pip_requirements": [], "pip_lockfile": None, "post_install": None}

    async def enabled():
        return [{"slug": "demo", "decl": decl, "root": tmp_path, "version": "1.0.0"}]

    monkeypatch.setattr(satellite_payload, "enabled_satellite_plugins", enabled)
    monkeypatch.setattr(satellite_payload, "payload_files", lambda root, d: {"install.sh": f})
    seen: list[bool] = []
    monkeypatch.setattr(satellite_payload, "_hash_payload",
                        _recording(satellite_payload._hash_payload, seen))
    doc = await satellite_payload.build_channel_manifest()
    assert list(doc["files"]) == ["demo/install.sh"]
    assert seen == [False]


@pytest.mark.asyncio
async def test_the_envelopes_are_signed_off_the_loop(monkeypatch) -> None:
    seen: list[bool] = []

    class _Identity:
        def signed_manifest(self, channel, manifest, *, serial_key=None):
            seen.append(_on_loop())
            return {"channel": channel, "manifest": manifest, "key": serial_key}

    def load() -> _Identity:
        seen.append(_on_loop())
        return _Identity()

    monkeypatch.setattr(server_identity, "load_or_create", load)
    doc = await main._signed_envelope("sounds", {"a": "b"}, serial_key="sounds@x")
    assert doc == {"channel": "sounds", "manifest": {"a": "b"}, "key": "sounds@x"}
    assert seen == [False, False]


def test_every_signed_manifest_route_uses_the_off_loop_envelope() -> None:
    """A new channel copying an old handler must not bring the file work
    back onto the loop: no route calls ``load_or_create`` directly."""
    import inspect

    for name in ("sounds_manifest_signed", "satellite_code_manifest_signed",
                 "satellite_plugins_manifest_signed", "wake_models_manifest_signed",
                 "wake_base_manifest_signed"):
        src = inspect.getsource(getattr(main, name))
        assert "_signed_envelope(" in src, name
        assert "load_or_create" not in src, name
