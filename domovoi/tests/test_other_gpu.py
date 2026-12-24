"""A graphics card that isn't NVIDIA is named, not silently "no GPU" (D4)."""

from __future__ import annotations

from pathlib import Path

from domovoi.handlers import homelab


def _drm(tmp_path: Path, **cards: str) -> str:
    for name, vendor in cards.items():
        device = tmp_path / name / "device"
        device.mkdir(parents=True)
        (device / "vendor").write_text(vendor + "\n", encoding="ascii")
    return str(tmp_path)


def test_amd_and_intel_are_found_each_once(tmp_path):
    root = _drm(tmp_path, card0="0x1002", card1="0x1002", card2="0x8086")
    (tmp_path / "card0-HDMI-A-1").mkdir()          # a connector, not a card
    (tmp_path / "renderD128").mkdir()
    assert homelab.other_gpu_vendors(root) == ["AMD", "Intel"]


def test_nvidia_virtual_and_management_adapters_are_not_named(tmp_path):
    # NVIDIA, Microsoft (WSL, Hyper-V), a server's ASPEED chip, virtio.
    root = _drm(tmp_path, card0="0x10de", card1="0x1414", card2="0x1a03", card3="0x1af4")
    assert homelab.other_gpu_vendors(root) == []


def test_no_sysfs_or_an_unreadable_card_is_nothing(tmp_path):
    assert homelab.other_gpu_vendors(str(tmp_path / "missing")) == []
    (tmp_path / "card0").mkdir()                    # no device/vendor
    assert homelab.other_gpu_vendors(str(tmp_path)) == []


def test_the_sentence_says_what_the_card_cant_do():
    assert homelab.other_gpu_note([]) == ""
    text = homelab.other_gpu_note(["AMD"])
    assert text.startswith("This server has AMD graphics.")
    assert "only use NVIDIA cards" in text and "processor" in text
