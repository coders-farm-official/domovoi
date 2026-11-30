"""Root never writes through a link the satellite account planted in its
own ``~/.domovoi`` (security review round 7, R7-SAT-3).

Root's provisioning code writes the config, the pairing token, the approval
record and code, the setup state and a discovered address into the
account's folder. With plain ``write_text`` a link planted under one of
those names made root overwrite whatever it pointed at. Every such write
now goes through ``net_settings.write_account_file`` (the folder opened
without following a link, a temporary file created exclusively, renamed
over the name), and the USB route's setup volume lives in root's own
folder. Needs symbolic links and ``dir_fd``: POSIX (CI runs it).
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from satellite import net_settings, server_identity
from satellite import portal_transport as pt
from satellite import provisioning_mode as pm

pytestmark = pytest.mark.skipif(
    os.open not in os.supports_dir_fd or not getattr(os, "O_NOFOLLOW", 0),
    reason="needs dir_fd and O_NOFOLLOW (POSIX)")


def _link(target: Path, link: Path) -> None:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"cannot make a symbolic link here: {e}")


@pytest.fixture
def victim(tmp_path):
    """A file outside the account's folder that root must never write."""
    path = tmp_path / "outside" / "victim"
    path.parent.mkdir()
    path.write_text("root's own\n", encoding="utf-8")
    return path


def _replaced_not_followed(link: Path, victim: Path) -> None:
    assert victim.read_text(encoding="utf-8") == "root's own\n"
    assert not link.is_symlink() and link.is_file()


def test_a_link_at_the_name_is_replaced_not_written_through(tmp_path, victim):
    folder = tmp_path / "home" / ".domovoi"
    folder.mkdir(parents=True, exist_ok=True)
    _link(victim, folder / "pairing_token")
    net_settings.write_account_file(folder / "pairing_token", b"tok", mode=0o600)
    _replaced_not_followed(folder / "pairing_token", victim)
    assert (folder / "pairing_token").read_bytes() == b"tok"
    assert stat.S_IMODE((folder / "pairing_token").stat().st_mode) == 0o600


def test_a_folder_that_is_a_link_is_refused(tmp_path, victim):
    home = tmp_path / "acct"
    home.mkdir()
    _link(victim.parent, home / ".domovoi")
    with pytest.raises(OSError):
        net_settings.write_account_file(home / ".domovoi" / "config.toml", b"x = 1\n")
    assert sorted(p.name for p in victim.parent.iterdir()) == ["victim"]


def test_as_root_the_file_is_the_account_s_before_it_has_its_name(tmp_path, monkeypatch):
    """Root (faked): the owner is the home folder's, set on the open file."""
    folder = tmp_path / "home" / ".domovoi"
    folder.mkdir(parents=True, exist_ok=True)
    chowned = []
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "fchown", lambda fd, uid, gid: chowned.append((uid, gid)))
    net_settings.write_account_file(folder / "approval_code", b"482913\n", mode=0o600)
    home = Path.home().stat()
    assert chowned == [(home.st_uid, home.st_gid)]
    assert stat.S_IMODE((folder / "approval_code").stat().st_mode) == 0o600


@pytest.mark.parametrize("name", ["CONFIG_PATH", "PAIRING_TOKEN_PATH", "STATE_FILE",
                                  "APPROVED_MARKER_PATH"])
def test_every_provisioning_write_into_the_account_folder(name, victim):
    path = getattr(pm, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    _link(victim, path)
    if name == "STATE_FILE":
        pm._write_state({"phase": "awaiting_provision"})
        assert json.loads(path.read_text(encoding="utf-8")) == {"phase": "awaiting_provision"}
    elif name == "APPROVED_MARKER_PATH":
        pm._write_not_approved()
        assert path.read_text(encoding="utf-8").startswith(pm.APPROVAL_NOT_APPROVED + "\n")
    else:
        pm._write_account_file(path, "written\n")
    _replaced_not_followed(path, victim)


def test_the_approval_code(tmp_path, victim):
    state = tmp_path / "home" / ".domovoi"
    state.mkdir(parents=True, exist_ok=True)
    _link(victim, state / "approval_code")
    t = pt.PortalTransport(ap_ssid="Domovoi-Setup-A4F2", ap_psk="unit-test-key",
                           device_profile="xvf3800_usb", state_dir=state)
    t.approval_code = "482913"
    t._persist_approval_code()
    _replaced_not_followed(state / "approval_code", victim)
    assert (state / "approval_code").read_text(encoding="utf-8") == "482913\n"
    assert stat.S_IMODE((state / "approval_code").stat().st_mode) == 0o600


def test_a_discovered_address(victim):
    path = server_identity.PENDING_SERVER_SIDECAR
    path.parent.mkdir(parents=True, exist_ok=True)
    _link(victim, path)
    assert server_identity.write_pending_server("ws://192.168.1.20:6370") is True
    _replaced_not_followed(path, victim)
    assert server_identity.read_pending_server()[0] == "ws://192.168.1.20:6370"


def test_the_setup_volume_is_root_s_and_never_follows_a_link(tmp_path, victim):
    assert pm.IMAGE_FILE.parent == pm.ROOT_STATE_DIR
    backend = pm.GadgetBackend()
    backend._run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, b"", b"")
    image = tmp_path / "var-lib-domovoi" / "setup_gadget.img"
    image.parent.mkdir(parents=True, exist_ok=True)
    _link(victim, image)
    backend.build_image(image, {"nonce": "a1b2"})
    _replaced_not_followed(image, victim)
    assert image.stat().st_size == pm.IMAGE_BYTES
    assert stat.S_IMODE(image.stat().st_mode) == 0o600
    # Its folder may not be a link either.
    linked = tmp_path / "linked"
    _link(victim.parent, linked)
    with pytest.raises(OSError):
        backend.build_image(linked / "setup_gadget.img", {"nonce": "a1b2"})
    assert sorted(p.name for p in victim.parent.iterdir()) == ["victim"]
