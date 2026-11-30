"""Satellite media prep — overlay editors (idempotent), payload assembly
(with the caches faked), rendered-script sanity, and the jobs API lifecycle
with the builder monkeypatched. No Docker, no network, no hardware."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import web.backend.api.satellite_media as media_api
from domovoi.db.session import engine
from domovoi.satellite_media import builder, cache, overlay, payload
from domovoi.tests.conftest import requires_db
from web.backend.main import app


# ─── overlay editors ──────────────────────────────────────────────────────


def test_config_txt_edit_is_idempotent() -> None:
    base = "# stock config\ndtparam=audio=on\n"
    once = overlay.edit_config_txt(base)
    assert "dtoverlay=dwc2,dr_mode=peripheral" in once
    assert overlay.edit_config_txt(once) == once


def test_cmdline_edit_single_line_and_idempotent() -> None:
    base = "console=serial0,115200 root=PARTUUID=xxx rootwait\n"
    once = overlay.edit_cmdline_txt(base)
    assert once.count("\n") == 1                       # single kernel line
    assert "modules-load=dwc2" in once
    assert "systemd.run=/boot/firmware/domovoi/firstrun.sh" in once
    assert overlay.edit_cmdline_txt(once) == once


def test_rendered_scripts_have_no_placeholders_or_crlf() -> None:
    firstrun = overlay.render_firstrun("domovoi", "respeaker_2mic_hat_v2", "voice")
    stage2 = overlay.render_stage2("domovoi")
    for script in (firstrun, stage2):
        assert "\r" not in script
        assert "@SAT_USER@" not in script and "@USER@" not in script.split("sed ")[0]
        assert script.startswith("#!/bin/bash")


# ─── payload assembly ─────────────────────────────────────────────────────


@pytest.fixture
def fake_repo(tmp_path, monkeypatch):
    """A minimal repo tree + isolated cache root."""
    repo = tmp_path / "repo"
    sat = repo / "satellite"
    (sat / "scripts").mkdir(parents=True)
    (sat / "client.py").write_text("# client\n", encoding="utf-8")
    (sat / "requirements.txt").write_text("requests==2.32.0\n", encoding="utf-8")
    (sat / "domovoi-satellite.service").write_text("[Unit]\n", encoding="utf-8")
    (sat / "scripts" / "domovoi-provisioning.service").write_text("[Unit]\n", encoding="utf-8")
    # The Wi-Fi guard and its unit (satellite/wifi_guard.py, 2026-10-23).
    (sat / "wifi_guard.py").write_text("# guard\n", encoding="utf-8")
    (sat / "scripts" / "domovoi-wifi-guard.service").write_text("[Unit]\n", encoding="utf-8")
    # The early unit's two files are string constants in net_settings.py.
    (sat / "net_settings.py").write_text(
        'EARLY_HELPER_TEXT = "#!/usr/bin/python3 -I\\nprint(1)\\n"\n'
        'EARLY_UNIT_TEXT = "[Service]\\nExecStart=/usr/bin/python3 -I /usr/local/lib/domovoi/set-hostname\\n"\n',
        encoding="utf-8")
    (sat / "scripts" / "domovoi-apply-payload").write_text("#!/bin/sh\n", encoding="utf-8")
    # Every root helper and the verifier `assemble` ships under system/:
    # the fixture used to stop at apply-payload, so both tests below failed
    # on the first helper added after it (domovoi-sync-time), on every box.
    for helper in ("domovoi-sync-time", "domovoi-reboot", "domovoi-wifi-reset",
                   "domovoi-wifi-adapt"):
        (sat / "scripts" / helper).write_text("#!/bin/sh\n", encoding="utf-8")
    (sat / "_ed25519.py").write_text("# verifier\n", encoding="utf-8")
    (sat / "xvf_guard.py").write_text("#!/usr/bin/python3 -I\n", encoding="utf-8")
    (sat / "secret.env").write_text("nope", encoding="utf-8")
    (repo / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    monkeypatch.setattr(cache, "CACHE_ROOT", tmp_path / "cache")
    (tmp_path / "cache" / "wheels" / "3.13").mkdir(parents=True)
    (tmp_path / "cache" / "wheels" / "3.13" / "pip-24.0-py3-none-any.whl").write_bytes(b"whl")
    # The Pi's wheels are held to the release's locks as they go onto a card.
    (sat / "locks").mkdir()
    (sat / "locks" / "pi-bootstrap.txt").write_text(
        f"pip==24.0 \\\n    --hash=sha256:{hashlib.sha256(b'whl').hexdigest()}\n", encoding="utf-8")
    return repo


@requires_db
def test_a_new_card_installs_and_enables_the_host_name_unit() -> None:
    """Stage 1 renders domovoi-hostname.service with the other units and
    enables it, so a new card sets domovoi-<room> before NetworkManager on
    every boot after setup (setup itself names it before the Wi-Fi join)."""
    firstrun = overlay.render_firstrun("domovoi", "xvf3800_usb", "voice")
    units = firstrun[firstrun.index("# 7. Units"):firstrun.index("# 7b.")]
    assert ('install -m 0755 -o root -g root \\\n      "$PAYDIR/system/domovoi-set-hostname" '
            "/usr/local/lib/domovoi/set-hostname") in units
    assert ('install -m 0644 -o root -g root \\\n      "$PAYDIR/system/domovoi-hostname.service" '
            "/usr/local/lib/systemd/system/domovoi-hostname.service") in units
    assert "EARLY_UNIT=domovoi-hostname" in units
    assert "systemctl enable domovoi-provisioning domovoi-bootstrap $EARLY_UNIT" in units
    # Both files come from the real net_settings.py, read without importing
    # it: the unit runs the root-owned helper, never the account's venv.
    repo = Path(__file__).resolve().parents[2]
    unit = payload.embedded_text(repo / "satellite" / "net_settings.py", "EARLY_UNIT_TEXT")
    helper = payload.embedded_text(repo / "satellite" / "net_settings.py", "EARLY_HELPER_TEXT")
    assert "ExecStart=/usr/bin/python3 -I /usr/local/lib/domovoi/set-hostname" in unit
    assert "satellite-venv" not in unit and "@HOME@" not in unit
    assert helper.startswith("#!/usr/bin/python3 -I") and "from satellite" not in helper
    assert not (repo / "satellite" / "scripts" / "domovoi-hostname.service").exists()


def test_assemble_and_finalize(fake_repo, tmp_path, monkeypatch):
    async def _no_plugins():
        return []

    monkeypatch.setattr(payload, "enabled_satellite_plugins", _no_plugins)
    ws = tmp_path / "ws"
    asm = asyncio.run(
        payload.assemble(
            ws, repo_root=fake_repo, python_version="3.13", os_release="trixie",
        )
    )
    pay = asm["dir"]
    assert (pay / "satellite" / "client.py").is_file()
    assert not (pay / "satellite" / "secret.env").exists()     # denylisted
    assert (pay / "wheels" / "pip-24.0-py3-none-any.whl").is_file()
    assert (pay / "system" / "domovoi-apply-payload").is_file()
    # The XVF3800 wrapper stage 1 installs root's (satellite/xvf_guard.py).
    assert (pay / "system" / "domovoi-xvf").read_text(encoding="utf-8").startswith(
        "#!/usr/bin/python3 -I")
    # The host name before the network (2026-10-12): the unit and its
    # root-owned helper, from the constants net_settings.py carries.
    assert (pay / "system" / "domovoi-hostname.service").read_text(encoding="utf-8").startswith("[Service]")
    assert (pay / "system" / "domovoi-set-hostname").read_text(encoding="utf-8") == \
        "#!/usr/bin/python3 -I\nprint(1)\n"
    assert any("debs" in w for w in asm["warnings"])           # empty bucket flagged

    manifest = json.loads((pay / "manifest.json").read_text(encoding="utf-8"))
    assert "satellite/client.py" in manifest["files"]

    fin = payload.finalize(ws, pay, overlay.render_stage2("domovoi"))
    assert fin["tar"].is_file() and len(fin["sha256"]) == 64
    with tarfile.open(fin["tar"]) as tf:
        names = tf.getnames()
    assert "payload/bootstrap/stage2.sh" in names


def test_a_tampered_cache_file_never_reaches_a_card(fake_repo, tmp_path, monkeypatch):
    """Review round 7, R7-SAT-1: the card builder holds the cache to its
    pins as it copies it onto a card (an offline kit or a hand can have
    filled it): a wheel no lock allows, a changed XVF3800 tool and a
    wake-word model that isn't its pin are left off, each said."""
    from domovoi.satellite_media import fetchers

    async def _no_plugins():
        return []

    monkeypatch.setattr(payload, "enabled_satellite_plugins", _no_plugins)
    xvf = {"xvf_host": b"xvf-tool", "libcommand_map.so": b"command-map"}
    monkeypatch.setattr(fetchers, "XVF_HOST_SHA256", {n: hashlib.sha256(b).hexdigest() for n, b in xvf.items()})
    monkeypatch.setattr(fetchers, "OWW_MODEL_FILES", {"melspectrogram.onnx": (hashlib.sha256(b"mel").hexdigest(), 3)})
    c = tmp_path / "cache"
    (c / "wheels" / "3.13" / "numpy-2.0.0-cp313-cp313-manylinux_2_28_aarch64.whl").write_bytes(b"swapped")
    (c / "oww_models").mkdir(parents=True)
    (c / "oww_models" / "melspectrogram.onnx").write_bytes(b"MEL")
    (c / "xvf_host").mkdir()
    (c / "xvf_host" / "xvf_host").write_bytes(b"root on every card")
    (c / "xvf_host" / "libcommand_map.so").write_bytes(xvf["libcommand_map.so"])

    def build():
        return asyncio.run(payload.assemble(tmp_path / "ws", repo_root=fake_repo, python_version="3.13",
                                            os_release="trixie"))

    asm = build()
    pay = asm["dir"]
    assert sorted(p.name for p in (pay / "wheels").iterdir()) == ["pip-24.0-py3-none-any.whl"]
    assert not (pay / "xvf_host").exists() and not (pay / "oww_models").exists()
    said = " ".join(asm["warnings"])
    assert "numpy-2.0.0" in said and "melspectrogram.onnx" in said
    assert "XVF3800 LED tool in the cache is not the pinned one" in said
    # The pinned files go on, and only those.
    (c / "xvf_host" / "xvf_host").write_bytes(xvf["xvf_host"])
    (c / "xvf_host" / "extra.sh").write_bytes(b"#!/bin/sh")
    (c / "oww_models" / "melspectrogram.onnx").write_bytes(b"mel")
    pay = build()["dir"]
    assert sorted(p.name for p in (pay / "xvf_host").iterdir()) == sorted(xvf)
    assert (pay / "oww_models" / "melspectrogram.onnx").read_bytes() == b"mel"


@requires_db
def test_builder_writes_overlay_to_fake_boot(fake_repo, tmp_path, monkeypatch):
    async def _no_plugins():
        return []

    monkeypatch.setattr(payload, "enabled_satellite_plugins", _no_plugins)
    monkeypatch.setattr(builder, "BUILDS_ROOT", tmp_path / "builds")

    boot = tmp_path / "boot"
    boot.mkdir()
    (boot / "config.txt").write_text("dtparam=audio=on\n", encoding="utf-8")
    (boot / "cmdline.txt").write_text("root=PARTUUID=x rootwait\n", encoding="utf-8")
    (boot / "bcm2710-rpi-zero-2-w.dtb").write_bytes(b"dtb")

    from domovoi.config import settings as core_settings

    monkeypatch.setattr(core_settings, "repo_dir", str(fake_repo))
    result = asyncio.run(
        builder.build(
            board_id="pi02w",
            mic_profile="respeaker_2mic_hat_v2",
            target_kind="drive",
            target_mount=boot,
            job_id="testjob",
            offline=False,          # skip cache fetches entirely
        )
    )
    assert result["ok"] is True
    assert (boot / "domovoi" / "payload.tar.gz").is_file()
    assert (boot / "domovoi" / "firstrun.sh").is_file()
    info = json.loads((boot / "domovoi" / "build-info.json").read_text(encoding="utf-8"))
    assert info["board"] == "pi02w"
    cfg = (boot / "config.txt").read_text(encoding="utf-8")
    assert "dwc2" in cfg
    # Re-running against the same card stays idempotent on the text edits.
    assert overlay.edit_config_txt(cfg) == cfg


def test_the_overlay_zip_carries_no_plaintext_passwords(tmp_path, monkeypatch):
    """WEB-1: the zip lives on the server and is fetched over HTTP, so the
    setup-AP key and the console password stay out of it — the dashboard
    shows both once instead. userconf.txt (the password HASH) still ships,
    so first boot is still unattended, and the README tells the operator
    how to add the setup-AP file by hand for a portal card."""
    # Payload assembly is someone else's test (and needs artifacts this box
    # may not have) — fake it so this one is about the overlay decision
    # alone, and stays DB-free.
    async def _assemble(workspace, **kw):
        payload_dir = Path(workspace) / "payload"
        payload_dir.mkdir(parents=True, exist_ok=True)
        return {"dir": payload_dir, "warnings": [], "plugins": []}

    def _finalize(workspace, payload_dir, stage2, status_helper=None):
        tar = Path(workspace) / "payload.tar.gz"
        tar.write_bytes(b"not really a tar")
        return {"tar": tar, "sha256": "0" * 64, "bytes": tar.stat().st_size}

    monkeypatch.setattr(payload, "assemble", _assemble)
    monkeypatch.setattr(payload, "finalize", _finalize)
    monkeypatch.setattr(builder, "BUILDS_ROOT", tmp_path / "builds")

    result = asyncio.run(
        builder.build(
            board_id="pi02w",
            mic_profile="respeaker_2mic_hat_v2",
            setup_transport="portal",       # the transport that bakes AP creds
            target_kind="zip",
            target_mount=None,
            job_id="zipjob",
            offline=False,
        )
    )
    import zipfile

    artifact = Path(result["artifact_path"])
    with zipfile.ZipFile(artifact) as zf:
        names = zf.namelist()
        readme = zf.read("README.txt").decode("utf-8")
        blob = b"".join(zf.read(n) for n in names if not n.endswith(".tar.gz"))

    assert "domovoi/ap.json" not in names
    assert "domovoi/console.json" not in names
    assert "domovoi/payload.tar.gz" in names
    # The password HASH still ships, so first boot stays unattended.
    # (openssl makes it; a box without openssl ships no userconf at all,
    # which is the pre-existing behaviour this change doesn't touch.)
    if shutil.which("openssl"):
        assert "userconf.txt" in names

    # Neither password appears anywhere in the archive, under any name.
    creds = result["credentials"]
    assert creds["ap"]["psk"].encode() not in blob
    assert creds["console"]["password"].encode() not in blob

    # The operator is told where the passwords are, and how to make the
    # portal work with a card built this way.
    assert "no passwords" in readme
    assert "domovoi/ap.json" in readme
    assert creds["ap"]["ssid"] in readme
    assert creds["ap"]["psk"] not in readme


def _zip_readme(tmp_path, monkeypatch, setup_transport: str) -> str:
    """README.txt of a zip build, with payload assembly faked as above."""
    async def _assemble(workspace, **kw):
        payload_dir = Path(workspace) / "payload"
        payload_dir.mkdir(parents=True, exist_ok=True)
        return {"dir": payload_dir, "warnings": [], "plugins": []}

    def _finalize(workspace, payload_dir, stage2, status_helper=None):
        tar = Path(workspace) / "payload.tar.gz"
        tar.write_bytes(b"not really a tar")
        return {"tar": tar, "sha256": "0" * 64, "bytes": tar.stat().st_size}

    monkeypatch.setattr(payload, "assemble", _assemble)
    monkeypatch.setattr(payload, "finalize", _finalize)
    monkeypatch.setattr(builder, "BUILDS_ROOT", tmp_path / "builds")
    result = asyncio.run(
        builder.build(
            board_id="pi02w",
            mic_profile="respeaker_2mic_hat_v2",
            setup_transport=setup_transport,
            target_kind="zip",
            target_mount=None,
            job_id=f"zip-{setup_transport}",
            offline=False,
        )
    )
    import zipfile

    with zipfile.ZipFile(Path(result["artifact_path"])) as zf:
        return zf.read("README.txt").decode("utf-8")


def test_the_zip_readme_follows_the_setup_route(tmp_path, monkeypatch):
    """A portal card is set up from a phone; only a USB card is plugged
    into the server. The README used to tell every zip to plug in — the
    one thing a Windows (WSL) install, where the zip is the only way to
    build a card, can't do."""
    portal = _zip_readme(tmp_path / "portal", monkeypatch, "portal")
    assert "set it up from a phone" in portal
    assert "plug it into the Domovoi server's USB" not in portal

    usb = _zip_readme(tmp_path / "usb", monkeypatch, "usb")
    assert "plug it into the Domovoi server's USB" in usb
    assert "from a phone" not in usb
    assert "domovoi/ap.json" not in usb


def test_the_zip_readme_on_windows_leads_with_the_card_helper(tmp_path, monkeypatch):
    """Inside WSL (the Windows installer's) the zip is the only way to
    build a card, and the tray icon's card helper puts it on the card: the
    README says so first, then the steps by hand for a household: add to
    config.txt and cmdline.txt (never replace cmdline.txt, which wouldn't
    boot), and save ap.json as "All files" (owner, 2026-10-17)."""
    monkeypatch.setattr(builder, "is_wsl", lambda: True)
    portal = _zip_readme(tmp_path / "win-portal", monkeypatch, "portal")
    first = portal.splitlines()[0]
    assert first == "On Windows, use Domovoi's tray icon → Prepare a room's SD card."
    for phrase in ("Never replace the card's cmdline.txt", "one long line", "type a space", "press End",
                   "very end", "All files", "ap.json.txt", "domovoi/ap.json",
                   "set it up from a phone", "no passwords", "choose No"):
        assert phrase in portal, phrase
    assert "plug it into the Domovoi server's USB" not in portal
    usb = _zip_readme(tmp_path / "win-usb", monkeypatch, "usb")
    assert usb.splitlines()[0] == first
    assert "ap.json" not in usb and "plug it into the Domovoi server's USB" in usb

    # Other hosts keep the README they had.
    monkeypatch.setattr(builder, "is_wsl", lambda: False)
    linux = _zip_readme(tmp_path / "linux", monkeypatch, "portal")
    assert linux.splitlines()[0] == "Domovoi satellite overlay"
    assert "tray icon" not in linux


def test_builder_refuses_non_boot_target(tmp_path):
    with pytest.raises(ValueError, match="boot partition"):
        asyncio.run(
            builder.build(
                board_id="pi02w",
                mic_profile="none",
                target_kind="drive",
                target_mount=tmp_path,   # empty dir — no config.txt
                job_id="x",
            )
        )


def test_builder_refuses_unsupported_board(tmp_path):
    with pytest.raises(ValueError, match="not supported"):
        asyncio.run(
            builder.build(
                board_id="radxa-zero3w",
                mic_profile="none",
                target_kind="zip",
                target_mount=None,
                job_id="x",
            )
        )


# ─── jobs API lifecycle (builder monkeypatched) ───────────────────────────

pytestmark_db = requires_db


def _truncate_jobs() -> None:
    async def _t():
        async with engine.begin() as conn:
            await conn.execute(text("TRUNCATE satellite_media_jobs RESTART IDENTITY"))

    asyncio.run(_t())


@requires_db
def test_jobs_api_lifecycle(monkeypatch, tmp_path):
    _truncate_jobs()

    async def fake_build(**kwargs):
        await kwargs["progress"]("assemble", 50, "faking it")
        artifact = tmp_path / "overlay.zip"
        artifact.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        return {"ok": True, "warnings": ["cache bucket 'debs' is empty"],
                "artifact_path": str(artifact), "offline": False}

    monkeypatch.setattr(media_api.builder, "build", fake_build)

    with TestClient(app, headers={"X-Requested-With": "domovoi-tests"}) as client:
        r = client.get("/api/satellites/media/status")
        assert r.status_code == 200
        body = r.json()
        assert any(b["id"] == "pi02w" and b["supported"] for b in body["boards"])
        assert any(b["id"] == "radxa-zero3w" and not b["supported"] for b in body["boards"])

        r = client.post(
            "/api/satellites/media/prepare",
            json={"board": "pi02w", "mic_profile": "none", "target": {"kind": "zip"}},
        )
        assert r.status_code == 200, r.text
        job_id = r.json()["job"]["id"]
        assert r.json()["attached"] is False

        # The background task completes quickly; poll the jobs list.
        import time as _time

        for _ in range(50):
            jobs = client.get("/api/satellites/media/jobs").json()
            if jobs and jobs[0]["status"] in ("done", "failed"):
                break
            _time.sleep(0.1)
        assert jobs[0]["status"] == "done", jobs[0]
        assert jobs[0]["has_artifact"] is True
        assert "artifact_path" not in jobs[0]          # server-local only

        r = client.get(f"/api/satellites/media/jobs/{job_id}/download")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("application/zip")

    _truncate_jobs()


@requires_db
def test_prepare_validates_inputs():
    with TestClient(app, headers={"X-Requested-With": "domovoi-tests"}) as client:
        r = client.post(
            "/api/satellites/media/prepare",
            json={"board": "radxa-zero3w", "mic_profile": "none", "target": {"kind": "zip"}},
        )
        assert r.status_code == 422
        r = client.post(
            "/api/satellites/media/prepare",
            json={"board": "pi02w", "mic_profile": "nope", "target": {"kind": "zip"}},
        )
        assert r.status_code == 422
