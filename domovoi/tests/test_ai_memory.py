"""AI needs a computer with enough memory (owner, 2026-12-24).

One line in scripts/linux/provision.sh (``AI_MIN_MEM=GB:MiB``) is read by
the server (domovoi/ai_memory.py); the Linux installer's behaviour is in the
provision harness (case_ai_needs_memory_*). Windows Setup and the Mac
installer refuse to install under 16 GB, which is checked here.
"""

from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient

from domovoi import ai_features, ai_memory, config_env_writer
from domovoi.config import settings
from domovoi.main import app as core_app
from domovoi.tests.auth_testkit import bearer, install_fake_db

LOCAL = "http://localhost:11434"
# What Linux reports for computers sold as 8, 12, 16 (and 16 with 2 GB lent
# to the graphics chip) and 24 GB.
EIGHT, TWELVE, SIXTEEN, SIXTEEN_SHARED, TWENTY_FOUR = 7800, 11900, 15972, 13900, 23800


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A Linux box with a chosen memory and its own .env."""
    env = tmp_path / ".env"
    monkeypatch.setattr(config_env_writer, "_ENV_FILE", env)
    for key in ("AI_ANY_MEMORY", "AI_FEATURES"):
        monkeypatch.delenv(key, raising=False)
    meminfo = tmp_path / "meminfo"
    monkeypatch.setattr(ai_memory, "MEMINFO", meminfo)
    monkeypatch.setattr(ai_memory, "_in_a_vm", lambda: False)

    def memory(mib: int) -> None:
        meminfo.write_text(f"MemTotal:       {mib * 1024} kB\n", encoding="ascii")

    memory(EIGHT)
    return memory, env


def test_the_line_is_read_from_provision_sh() -> None:
    gb, cut = ai_memory.threshold()
    text = ai_memory.SCRIPT.read_text(encoding="utf-8")
    assert re.findall(r"^AI_MIN_MEM=\S+$", text, re.M) == [f"AI_MIN_MEM={gb}:{cut}"]
    assert gb == 16
    # A computer sold as 12 GB never passes, one sold as 16 GB always does.
    assert 12 * 1024 < cut < SIXTEEN_SHARED


@pytest.mark.parametrize("mib,refused", [
    (EIGHT, True), (TWELVE, True), (SIXTEEN_SHARED, False), (SIXTEEN, False), (TWENTY_FOUR, False)])
def test_linux_memtotal(box, mib, refused) -> None:
    box[0](mib)
    assert (ai_memory.refusal(LOCAL) is not None) is refused


def test_what_it_says(box) -> None:
    assert ai_memory.refusal(LOCAL) == (
        "AI chat and questions need a computer with at least 16 GB of memory. "
        "This one has about 8 GB.")


def test_models_on_another_computer_are_never_refused(box) -> None:
    for url in ("http://192.168.1.50:11434", "http://gpu-box.lan:11434"):
        assert ai_memory.refusal(url) is None, url
    for url in (LOCAL, "http://127.0.0.1:11434", "http://[::1]:11434", ""):
        assert ai_memory.refusal(url), url


def test_the_override(box, monkeypatch) -> None:
    box[1].write_text("AI_ANY_MEMORY=true\n", encoding="utf-8")
    assert ai_memory.refusal(LOCAL) is None


def test_a_virtual_machines_cap_is_never_judged(box, monkeypatch) -> None:
    box[0](9900)                       # the 10 GB VM of a 16 GB Windows PC
    monkeypatch.setattr(ai_memory, "_in_a_vm", lambda: True)
    assert ai_memory.refusal(LOCAL) is None


def test_windows_and_mac_already_refuse_anything_under_the_line() -> None:
    """Their installers don't ask about AI on a small computer because they
    don't install on one. If the AI line ever rises above their floor, they
    need the question's "no" path first."""
    cut = ai_memory.threshold()[1]
    root = ai_memory.SCRIPT.parents[2]
    windows = (root / "windows/helper/Preflight.cs").read_text(encoding="utf-8")
    floor_gb = int(re.search(r"MinRamGb = (\d+);", windows).group(1))
    assert floor_gb * 1024 >= cut
    mac = (root / "mac/Sources/DomovoiMacKit/Preflight.swift").read_text(encoding="utf-8")
    floor_gb = int(re.search(r"minMemoryBytes: UInt64 = (\d+) << 30", mac).group(1))
    assert floor_gb * 1024 >= cut
    pkg = (root / "mac/installer/distribution.xml").read_text(encoding="utf-8")
    floor_gb = int(re.search(r"mem < (\d+) \* 1024 \* 1024 \* 1024", pkg).group(1))
    assert floor_gb * 1024 >= cut


def test_memory_that_cant_be_read_refuses_nothing(box, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(ai_memory, "MEMINFO", tmp_path / "missing")
    assert ai_memory.refusal(LOCAL) is None
    monkeypatch.setattr(ai_memory, "SCRIPT", tmp_path / "missing")
    assert ai_memory.threshold() is None


# ─── Settings: the core's save ────────────────────────────────────────────


@pytest.fixture
def core(box, monkeypatch):
    import domovoi.db.repositories as repos
    import domovoi.main as main_mod

    monkeypatch.setattr(settings, "ollama_url", LOCAL)
    monkeypatch.setattr(settings, "ai_features", False)
    box[1].write_text("AI_FEATURES=false\n", encoding="utf-8")
    install_fake_db(monkeypatch, admin=True, sessions={"admin-token"})
    core_app.state.config_apply_lock = asyncio.Lock()

    @asynccontextmanager
    async def fake_scope():
        yield object()

    class FakeLog:
        def __init__(self, _s):
            pass

        async def log(self, **_kw):
            pass

    monkeypatch.setattr(main_mod, "session_scope", fake_scope)
    monkeypatch.setattr(repos, "IntentLogRepository", FakeLog)
    return box


async def _save(changes: dict) -> dict:
    async with AsyncClient(transport=ASGITransport(app=core_app, raise_app_exceptions=False),
                           base_url="http://test") as c:
        r = await c.post("/v1/admin/config", json={"changes": changes}, headers=bearer("admin-token"))
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_turning_ai_on_is_refused_on_a_small_computer(core) -> None:
    out = await _save({"ai_features": True})
    assert "at least 16 GB" in out["rejected"]["ai_features"]
    assert "ai_features" not in out["applied"]
    assert not ai_features.read(core[1])


@pytest.mark.asyncio
async def test_turning_ai_on_works_with_more_memory_or_models_elsewhere(core) -> None:
    core[0](TWENTY_FOUR)
    assert (await _save({"ai_features": True}))["rejected"] == {}
    assert ai_features.read(core[1])


@pytest.mark.asyncio
async def test_saving_another_computers_models_in_the_same_press(core) -> None:
    out = await _save({"ai_features": True, "ollama_url": "http://192.168.1.50:11434"})
    assert "ai_features" not in out["rejected"]


@pytest.mark.asyncio
async def test_an_ai_that_is_on_is_left_on(core) -> None:
    core[1].write_text("AI_FEATURES=true\n", encoding="utf-8")
    assert (await _save({"ai_features": True}))["rejected"] == {}
