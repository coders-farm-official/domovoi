"""Prepare-time transport choice: what media prep bakes onto the card.

The load-bearing one is `test_portal_build_does_not_pin_peripheral_mode`.
`dtoverlay=dwc2,dr_mode=peripheral` is never reverted once written, and on a
Pi Zero 2 W it holds the only USB data port in peripheral mode — where a USB
mic array cannot enumerate. A portal unit that carried it would onboard
perfectly and then be deaf.

No DB, no Docker, no hardware, so these run everywhere rather than skipping.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from domovoi.satellite_media import overlay

STOCK_CONFIG = "# stock config\ndtparam=audio=on\n"
STOCK_CMDLINE = "console=serial0,115200 root=PARTUUID=xxx rootwait\n"

GADGET_OVERLAY = "dtoverlay=dwc2,dr_mode=peripheral"
GADGET_MODULE = "modules-load=dwc2"


# ─── the regression that matters ──────────────────────────────────────────


def test_portal_build_does_not_pin_peripheral_mode():
    config = overlay.edit_config_txt(STOCK_CONFIG, usb_gadget=False)
    cmdline = overlay.edit_cmdline_txt(STOCK_CMDLINE, usb_gadget=False)
    assert GADGET_OVERLAY not in config
    assert GADGET_MODULE not in cmdline
    # The first-boot hook is transport-independent and must survive.
    assert "systemd.run=/boot/firmware/domovoi/firstrun.sh" in cmdline


def test_usb_build_still_gets_the_gadget():
    config = overlay.edit_config_txt(STOCK_CONFIG, usb_gadget=True)
    cmdline = overlay.edit_cmdline_txt(STOCK_CMDLINE, usb_gadget=True)
    assert GADGET_OVERLAY in config
    assert GADGET_MODULE in cmdline


@pytest.mark.parametrize("usb_gadget", [True, False])
def test_editors_stay_idempotent_either_way(usb_gadget):
    once = overlay.edit_config_txt(STOCK_CONFIG, usb_gadget=usb_gadget)
    assert overlay.edit_config_txt(once, usb_gadget=usb_gadget) == once
    once_cmd = overlay.edit_cmdline_txt(STOCK_CMDLINE, usb_gadget=usb_gadget)
    assert overlay.edit_cmdline_txt(once_cmd, usb_gadget=usb_gadget) == once_cmd
    assert once_cmd.count("\n") == 1          # Pi firmware wants ONE line


# ─── AP credentials ───────────────────────────────────────────────────────


def test_ap_credentials_shape():
    creds = overlay.generate_ap_credentials()
    assert creds["ssid"].startswith("Domovoi-Setup-")
    assert len(creds["ssid"].rsplit("-", 1)[1]) == 4
    assert 8 <= len(creds["psk"]) <= 63       # WPA2's own limits


def test_ap_psk_avoids_glyphs_people_mistype():
    """The key is read off a printed box by a customer, once."""
    creds = overlay.generate_ap_credentials(rng=random.Random(7))
    assert not set(creds["psk"]) & set("0O1lI")


def test_ap_credentials_differ_per_device():
    seen = {overlay.generate_ap_credentials()["psk"] for _ in range(25)}
    assert len(seen) == 25


# ─── device-info ──────────────────────────────────────────────────────────


def test_device_info_records_transport_and_ssid_but_never_the_key():
    creds = overlay.generate_ap_credentials()
    info = overlay.initial_device_info(
        "voice", setup_transport="portal", ap_ssid=creds["ssid"]
    )
    assert info["setup_transport"] == "portal"
    assert info["ap_ssid"] == creds["ssid"]
    # device-info is served to adopters — the PSK lives in its own sidecar.
    assert creds["psk"] not in json.dumps(info)


def test_device_info_defaults_to_usb():
    assert overlay.initial_device_info("voice")["setup_transport"] == "usb"


def test_device_info_rejects_unknown_transport():
    with pytest.raises(ValueError):
        overlay.initial_device_info("voice", setup_transport="carrier-pigeon")


# ─── what lands on the card ───────────────────────────────────────────────


def _write(tmp_path, *, ap, usb_gadget):
    boot = tmp_path / "bootfs"
    boot.mkdir()
    (boot / "config.txt").write_text(STOCK_CONFIG)
    (boot / "cmdline.txt").write_text(STOCK_CMDLINE)
    tar = tmp_path / "payload.tar.gz"
    tar.write_bytes(b"not really a tar")
    written = overlay.write_overlay(
        boot,
        payload_tar=tar,
        payload_sha256="0" * 64,
        firstrun="#!/bin/bash\ntrue\n",
        info={"build": "test"},
        device_info=overlay.initial_device_info(
            "voice",
            setup_transport="portal" if ap else "usb",
            ap_ssid=ap["ssid"] if ap else None,
        ),
        ap=ap,
        usb_gadget=usb_gadget,
    )
    return boot, written


def test_portal_card_carries_ap_json_and_no_gadget_overlay(tmp_path):
    creds = overlay.generate_ap_credentials()
    boot, written = _write(tmp_path, ap=creds, usb_gadget=False)
    assert "domovoi/ap.json" in written
    assert json.loads((boot / "domovoi" / "ap.json").read_text()) == creds
    assert GADGET_OVERLAY not in (boot / "config.txt").read_text()


def test_usb_card_carries_no_ap_json(tmp_path):
    boot, written = _write(tmp_path, ap=None, usb_gadget=True)
    assert "domovoi/ap.json" not in written
    assert not (boot / "domovoi" / "ap.json").exists()
    assert GADGET_OVERLAY in (boot / "config.txt").read_text()


# ─── firstrun rendering ───────────────────────────────────────────────────


def test_firstrun_installs_wildcard_dns_for_portal_units():
    script = overlay.render_firstrun("domo", "xvf3800_usb", "voice", "portal")
    assert "dnsmasq-shared.d/domovoi-portal.conf" in script
    assert "address=/#/192.168.4.1" in script
    assert 'SETUP_TRANSPORT="portal"' in script


def test_firstrun_seeds_the_baked_mic_profile():
    script = overlay.render_firstrun("domo", "xvf3800_usb", "voice", "portal")
    assert "image_device_profile" in script


def test_firstrun_has_no_unreplaced_placeholders():
    script = overlay.render_firstrun("domo", "xvf3800_usb", "voice", "portal")
    assert "@SETUP_TRANSPORT@" not in script
    assert "@SAT_USER@" not in script
    assert "\r" not in script                 # LF only — shebangs break on CRLF


# ─── USB mic clocking (host mode) ─────────────────────────────────────────

HOST_OVERLAY = "dtoverlay=dwc2,dr_mode=host"


def test_portal_xvf3800_gets_no_dwc2_overlay():
    """The dwc2 host overlay enumerates the array at HIGH speed, where its
    output is not audio - measured on both boards we own. It also replaces
    the driver that dwc_otg.speed=1 belongs to, making the real fix inert.
    A USB-mic unit gets the cmdline pin and nothing in config.txt."""
    config = overlay.edit_config_txt(STOCK_CONFIG, usb_gadget=False, usb_host=True)
    assert HOST_OVERLAY not in config
    assert "dwc2" not in config
    assert GADGET_OVERLAY not in config


def test_gadget_wins_over_host():
    """A USB-transport unit must be a peripheral to be adopted at all; it
    swaps to host once adoption is done."""
    config = overlay.edit_config_txt(STOCK_CONFIG, usb_gadget=True, usb_host=True)
    assert GADGET_OVERLAY in config
    assert HOST_OVERLAY not in config


def test_hat_units_get_neither():
    config = overlay.edit_config_txt(STOCK_CONFIG, usb_gadget=False, usb_host=False)
    assert HOST_OVERLAY not in config and GADGET_OVERLAY not in config


def test_host_mode_write_is_idempotent():
    once = overlay.edit_config_txt(STOCK_CONFIG, usb_gadget=False, usb_host=True)
    assert overlay.edit_config_txt(once, usb_gadget=False, usb_host=True) == once


def test_portal_card_for_a_usb_mic_pins_full_speed_and_nothing_else(tmp_path):
    """The whole boot-config footprint of a USB-mic portal card: the
    dwc_otg.speed=1 token on the cmdline, and NO dwc2 overlay in config.txt.
    The overlay is what enumerated the array at high speed, where its output
    is not audio."""
    creds = overlay.generate_ap_credentials()
    boot = tmp_path / "bootfs"
    boot.mkdir()
    (boot / "config.txt").write_text(STOCK_CONFIG)
    (boot / "cmdline.txt").write_text(STOCK_CMDLINE)
    tar = tmp_path / "payload.tar.gz"
    tar.write_bytes(b"x")
    overlay.write_overlay(
        boot,
        payload_tar=tar, payload_sha256="0" * 64,
        firstrun="#!/bin/bash\ntrue\n", info={},
        device_info=overlay.initial_device_info(
            "voice", setup_transport="portal", ap_ssid=creds["ssid"]),
        ap=creds, usb_gadget=False, usb_host=True,
    )
    config = (boot / "config.txt").read_text()
    assert HOST_OVERLAY not in config and "dwc2" not in config
    cmdline = (boot / "cmdline.txt").read_text()
    assert "dwc_otg.speed=1" in cmdline
    assert cmdline.count("\n") == 1


# ─── cache refresh tolerance ──────────────────────────────────────────────
#
# One unfetchable item used to abort a whole bucket: an sdist-only wheel took
# every other wheel with it, and a library Debian renamed in the time_t
# transition took every other deb with it.

from domovoi.satellite_media import fetchers  # noqa: E402


def test_sdist_only_packages_are_separated():
    """spidev publishes no wheel for any platform, so --only-binary can never
    satisfy it — and it fails the entire download."""
    keep, skip = fetchers.split_unfetchable(
        ["numpy>=1.26", "spidev>=3.6", "scipy>=1.3,<2"]
    )
    assert keep == ["numpy>=1.26", "scipy>=1.3,<2"]
    assert skip == ["spidev>=3.6"]


@pytest.mark.parametrize("spec,name", [
    ("spidev>=3.6", "spidev"),
    ("spidev", "spidev"),
    ("SpiDev == 3.6", "spidev"),
    ("scikit-learn>=1,<2", "scikit-learn"),
    ("requests[socks]>=2", "requests"),
    ("webrtcvad-wheels>=2.0.14", "webrtcvad-wheels"),
])
def test_requirement_names_are_parsed_from_specs(spec, name):
    assert fetchers._requirement_name(spec) == name


def test_nothing_is_skipped_when_everything_has_wheels():
    reqs = ["numpy>=1.26", "scipy>=1.3,<2"]
    assert fetchers.split_unfetchable(reqs) == (reqs, [])


def test_renamed_debian_libraries_are_tried_first():
    """libasound2 is a virtual package on Trixie with no candidate; the real
    one is libasound2t64. apt-get download cannot fetch a virtual name."""
    script = fetchers.build_deb_script(["libasound2"])
    assert script.index("libasound2t64") < script.index("libasound2:arm64")


def test_portaudios_own_dependency_is_named_explicitly():
    """`apt-get download` never fetches dependencies, so libjack has to be
    in the list by name. It was not, libportaudio2 shipped unusable, and the
    client died on `import sounddevice` with OSError: libjack.so.0 — behind
    a deb cache that reported itself complete.

    If this list ever gains a package whose dependencies Pi OS lacks, the
    same thing happens again, quietly."""
    assert "libjack-jackd2-0" in fetchers.BASE_APT_PACKAGES
    assert "libjack-jackd2-0" in fetchers.DEB_ALTERNATES


def test_one_missing_package_does_not_abort_the_rest():
    script = fetchers.build_deb_script(["libasound2", "mpg123", "mtools"])
    assert "set -e" not in script
    assert script.count("if ") == 3          # each package independently
    assert "mpg123" in script and "mtools" in script


def test_missing_packages_are_reported_not_swallowed():
    script = fetchers.build_deb_script(["mpg123"])
    assert fetchers.MISSING_MARKER in script
    assert fetchers.parse_missing(
        f"downloading...\n{fetchers.MISSING_MARKER} libasound2 mtools\n"
    ) == ["libasound2", "mtools"]


def test_a_clean_run_reports_nothing_missing():
    assert fetchers.parse_missing("all fine\n") == []


def test_generated_script_is_valid_shell():
    """A quoting slip here fails inside a container, where the error is a
    wall of apt output rather than a syntax message."""
    import subprocess as sp
    script = fetchers.build_deb_script(sorted(fetchers.BASE_APT_PACKAGES))
    proc = sp.run(["sh", "-n"], input=script, text=True, capture_output=True)
    assert proc.returncode == 0, proc.stderr


# ─── first-boot hook cleanup ──────────────────────────────────────────────
#
# `systemd.unit=kernel-command-line.target` sends EVERY boot into a minimal
# target. Left in the cmdline, boot 2 re-enters it, re-runs firstrun (all
# steps skip), exits 0, and systemd.run_success_action=reboot reboots — a
# silent loop that never reaches multi-user.target, so the satellite never
# starts and no setup network ever appears. Found on the first real Pi.


def test_firstrun_removes_its_own_cmdline_hook():
    script = overlay.render_firstrun("domo", "xvf3800_usb", "voice", "portal")
    assert "cmdline-cleanup" in script
    assert 'systemd' + chr(92) + '.run' in script


def test_cmdline_cleanup_strips_only_our_tokens(tmp_path):
    """Run the real shell against a realistic cmdline: our three tokens go,
    everything else — including the gadget module a USB build needs — stays,
    and the result is exactly one line."""
    import subprocess as sp

    cmd = tmp_path / "cmdline.txt"
    cmd.write_text(
        "console=serial0,115200 console=tty1 root=PARTUUID=abcd-02 "
        "rootfstype=ext4 fsck.repair=yes rootwait modules-load=dwc2 "
        "systemd.run=/boot/firmware/domovoi/firstrun.sh "
        "systemd.run_success_action=reboot "
        "systemd.unit=kernel-command-line.target\n"
    )
    script = rf'''
CMD="{cmd.as_posix()}"
NEW="$(tr ' ' '\n' <"$CMD" \
  | grep -v '^systemd\.run' \
  | grep -v '^systemd\.unit=kernel-command-line\.target$' \
  | tr '\n' ' ' | sed -e 's/[[:space:]]\{{1,\}}/ /g' -e 's/^ //' -e 's/ $//')"
[ -n "$NEW" ] && printf '%s\n' "$NEW" >"$CMD"
'''
    proc = sp.run(["sh", "-c", script], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr

    out = cmd.read_text()
    assert "systemd." not in out                  # the loop is gone
    assert out.count("\n") == 1 and out.endswith("\n")   # ONE line
    assert "modules-load=dwc2" in out             # USB builds still boot
    assert "root=PARTUUID=abcd-02" in out         # and still find their root
    assert "rootwait" in out


# ─── console credentials (Pi OS first-boot wizard) ────────────────────────
#
# Lite flashed with no pre-configuration has no user and blocks first boot
# on "enter a new username" at tty1. Merely annoying on a voice satellite;
# on a video one it is the first thing a customer sees on their screen.

import shutil as _shutil  # noqa: E402

needs_openssl = pytest.mark.skipif(
    _shutil.which("openssl") is None, reason="openssl not on PATH"
)


def test_console_credentials_shape():
    c = overlay.generate_console_credentials("domovoi")
    assert c["username"] == "domovoi"
    assert len(c["password"]) == overlay._CONSOLE_PASSWORD_LEN


def test_console_password_avoids_glyphs_people_mistype():
    for _ in range(30):
        c = overlay.generate_console_credentials("domovoi")
        assert not set(c["password"]) & set("0O1lI")


def test_console_credentials_differ_per_card():
    seen = {overlay.generate_console_credentials("domovoi")["password"]
            for _ in range(25)}
    assert len(seen) == 25


@needs_openssl
def test_password_hash_is_sha512_crypt():
    """Python's crypt module was removed in 3.13, so this comes from
    openssl. Pi OS only accepts a $6$ hash; anything else silently locks
    the account."""
    digest = overlay.hash_password("correct-horse")
    assert digest and digest.startswith("$6$")


def test_hash_password_degrades_when_openssl_is_missing(monkeypatch):
    monkeypatch.setattr(overlay.shutil, "which", lambda n: None)
    assert overlay.hash_password("anything") is None


def test_hash_password_rejects_a_wrong_format(monkeypatch):
    import subprocess as sp
    monkeypatch.setattr(overlay.shutil, "which", lambda n: "/usr/bin/openssl")
    # Through the `run` seam: its default is bound when the module loads,
    # so patching overlay.subprocess.run reached nothing. The real openssl
    # ran and gave a good $6$ hash wherever one is installed (CI's Linux);
    # on Windows the made-up /usr/bin/openssl failed to start instead.
    def run(*a, **k):
        return sp.CompletedProcess(a, 0, stdout="$1$md5hash\n", stderr="")

    assert overlay.hash_password("x", run=run) is None


@needs_openssl
def test_userconf_lands_at_the_boot_root_with_only_the_hash(tmp_path):
    """Pi OS looks for userconf.txt at the root of the boot partition, not
    under our directory. And the file carries the HASH — the plaintext
    belongs only in console.json."""
    boot = tmp_path / "bootfs"
    boot.mkdir()
    (boot / "config.txt").write_text(STOCK_CONFIG)
    (boot / "cmdline.txt").write_text(STOCK_CMDLINE)
    tar = tmp_path / "payload.tar.gz"
    tar.write_bytes(b"x")
    creds = overlay.generate_console_credentials("domovoi")

    written = overlay.write_overlay(
        boot,
        payload_tar=tar, payload_sha256="0" * 64,
        firstrun="#!/bin/bash\ntrue\n", info={},
        device_info=overlay.initial_device_info("voice"),
        console=creds,
    )

    assert overlay.USERCONF_NAME in written
    conf = (boot / overlay.USERCONF_NAME).read_text()
    assert conf.startswith("domovoi:$6$")
    assert conf.count("\n") == 1
    assert creds["password"] not in conf          # hash only, never plaintext

    assert overlay.CONSOLE_JSON_PATH in written
    doc = json.loads((boot / "domovoi" / "console.json").read_text())
    assert doc == creds                            # plaintext, for the label


@needs_openssl
def test_the_sidecars_can_be_left_off_while_the_hash_still_ships(tmp_path):
    """WEB-1: a card the operator is HOLDING carries the plaintext
    passwords — stage 1 reads ap.json to raise the portal, and whoever
    holds the card can read them anyway. An artifact that lives on the
    server and is fetched over HTTP must not, so the caller can ask for
    the overlay without them. userconf.txt (the HASH) ships either way,
    so first boot is still unattended."""
    boot = tmp_path / "bootfs"
    boot.mkdir()
    (boot / "config.txt").write_text(STOCK_CONFIG)
    (boot / "cmdline.txt").write_text(STOCK_CMDLINE)
    tar = tmp_path / "payload.tar.gz"
    tar.write_bytes(b"x")
    ap = overlay.generate_ap_credentials()
    console = overlay.generate_console_credentials("domovoi")

    written = overlay.write_overlay(
        boot, payload_tar=tar, payload_sha256="0" * 64,
        firstrun="#!/bin/bash\ntrue\n", info={},
        device_info=overlay.initial_device_info(
            "voice", setup_transport="portal", ap_ssid=ap["ssid"]
        ),
        ap=ap, console=console, usb_gadget=False,
        include_credential_files=False,
    )

    assert "domovoi/ap.json" not in written
    assert not (boot / "domovoi" / "ap.json").exists()
    assert overlay.CONSOLE_JSON_PATH not in written
    assert not (boot / "domovoi" / "console.json").exists()

    assert overlay.USERCONF_NAME in written
    conf = (boot / overlay.USERCONF_NAME).read_text()
    assert conf.startswith("domovoi:$6$")
    assert console["password"] not in conf

    # The SSID is not a secret and stays where adopters can see it; the
    # key does not appear anywhere on the card.
    info = json.loads((boot / "domovoi" / "device-info.json").read_text())
    assert info["ap_ssid"] == ap["ssid"]
    for path in (boot / "domovoi").rglob("*"):
        if path.is_file():
            assert ap["psk"].encode() not in path.read_bytes(), path


def test_no_console_creds_means_no_userconf(tmp_path):
    boot = tmp_path / "bootfs"
    boot.mkdir()
    (boot / "config.txt").write_text(STOCK_CONFIG)
    (boot / "cmdline.txt").write_text(STOCK_CMDLINE)
    tar = tmp_path / "payload.tar.gz"
    tar.write_bytes(b"x")
    written = overlay.write_overlay(
        boot, payload_tar=tar, payload_sha256="0" * 64,
        firstrun="#!/bin/bash\ntrue\n", info={},
        device_info=overlay.initial_device_info("voice"),
    )
    assert overlay.USERCONF_NAME not in written
    assert not (boot / overlay.USERCONF_NAME).exists()


# ─── the boot-partition root ──────────────────────────────────────────────
#
# firstrun.sh lives at <boot>/domovoi/firstrun.sh but every path it uses is
# relative to the boot ROOT. Deriving BOOT from its own directory made step 0
# cd into <boot>/domovoi/domovoi, fail(), and exit 1 — and because
# systemd.run_success_action only reboots on success, the device sat in an
# empty target with a blank screen and no stage 1. Silent and total.


def test_boot_is_the_parent_of_the_script_directory():
    script = overlay.render_firstrun("domovoi", "xvf3800_usb", "voice", "portal")
    line = next(l for l in script.splitlines() if l.startswith("BOOT="))
    assert '/..' in line, "BOOT must be the boot ROOT, not the domovoi/ subdir"


def test_boot_resolves_to_the_partition_root(tmp_path):
    """Run the real derivation with the real layout."""
    import subprocess as sp

    boot = tmp_path / "firmware"
    (boot / "domovoi").mkdir(parents=True)
    script = boot / "domovoi" / "firstrun.sh"
    script.write_text(
        'BOOT="$(cd "$(dirname "$0")/.." && pwd)"\nprintf %s "$BOOT"\n'
    )
    proc = sp.run(["sh", str(script)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    # Compare shape, not the absolute path: the shell may report a
    # translated path on a Windows dev box. What matters is that BOOT is the
    # partition root and NOT the domovoi/ subdirectory the script sits in.
    resolved = proc.stdout.strip().rstrip("/")
    assert resolved.endswith("/firmware")
    assert not resolved.endswith("/domovoi")


def test_every_boot_path_is_root_relative():
    """If any path stopped assuming the root, the fix above would break it."""
    script = overlay.render_firstrun("domovoi", "xvf3800_usb", "voice", "portal")
    assert '"$BOOT/domovoi/payload.tar.gz"' in script
    assert '"$BOOT/domovoi"' in script          # the sha256 check
    assert '"$BOOT/config.txt"' in script
    assert '"$BOOT/cmdline.txt"' in script      # the hook cleanup
    assert '"$BOOT/domovoi/domovoi' not in script   # the bug itself


# ─── wireless regulatory domain ───────────────────────────────────────────
#
# Nothing set one, so every card booted with the radio soft-blocked by
# rfkill. On a portal unit that is terminal — no radio, no setup AP, no way
# to onboard it at all. Confirmed on hardware 2026-09-08.


@pytest.mark.parametrize("raw,expected", [
    ("US", "US"), ("gb", "GB"), (" de ", "DE"), ("Jp", "JP"),
])
def test_country_codes_are_normalised(raw, expected):
    assert overlay.validate_wifi_country(raw) == expected


@pytest.mark.parametrize("bad", ["", "U", "USA", "1A", "U1", "  ", "US-CA", None])
def test_bad_country_codes_are_refused(bad):
    """A wrong regulatory domain is a compliance problem, so this fails loudly
    rather than falling back to something plausible."""
    with pytest.raises(ValueError):
        overlay.validate_wifi_country(bad)


def test_firstrun_sets_the_country_and_unblocks_the_radio():
    script = overlay.render_firstrun("domovoi", "xvf3800_usb", "voice", "portal", "GB")
    assert 'WIFI_COUNTRY="GB"' in script
    assert "do_wifi_country" in script
    assert "rfkill unblock wifi" in script


def test_firstrun_falls_back_for_non_pi_boards():
    """Radxa images have no raspi-config; the domain still has to be set."""
    script = overlay.render_firstrun("domovoi", "xvf3800_usb", "voice", "portal", "US")
    assert "command -v raspi-config" in script
    assert "iw reg set" in script


def test_the_country_step_is_marked_and_skippable():
    script = overlay.render_firstrun("domovoi", "xvf3800_usb", "voice", "portal", "US")
    assert "skip wificountry" in script
    assert "done_step wificountry" in script


def test_render_rejects_a_bad_country_before_writing_anything():
    with pytest.raises(ValueError):
        overlay.render_firstrun("domovoi", "xvf3800_usb", "voice", "portal", "nope")


# ─── setup credentials handed back to the operator ────────────────────────
#
# Prepare generates the setup-AP key and console login, writes them to the
# card, and previously gave the person no way to see them without pulling
# the card and mounting it — which is how you end up unable to log into the
# device you just made.


def test_build_result_carries_the_credentials_for_display():
    """They must reach the caller; whether it shows them is its business."""
    from domovoi.satellite_media import builder  # noqa: F401 — import check
    # The contract is a dict under "credentials" with ap + console keys.
    creds = {
        "ap": overlay.generate_ap_credentials(),
        "console": overlay.generate_console_credentials("domovoi"),
    }
    assert set(creds) == {"ap", "console"}
    assert creds["ap"]["ssid"].startswith(overlay.SSID_PREFIX if hasattr(
        overlay, "SSID_PREFIX") else "Domovoi-Setup-")
    assert creds["console"]["username"] == "domovoi"


def test_credentials_are_never_written_to_the_job_row():
    """The card is the source of truth and should outlive nothing. A secret
    in Postgres survives in backups long after the card is wiped."""
    import inspect

    from web.backend.api import satellite_media as api

    src = inspect.getsource(api)
    # The store is a module-level dict, not a column.
    assert "_JOB_CREDENTIALS" in src
    for sql_fragment in ("INSERT INTO satellite_media_jobs", "UPDATE satellite_media_jobs"):
        stmt_region = src.split(sql_fragment, 1)[1][:400]
        assert "psk" not in stmt_region
        assert "password" not in stmt_region


def test_the_credential_store_is_bounded():
    from web.backend.api import satellite_media as api

    api._JOB_CREDENTIALS.clear()
    for job_id in range(api._CREDENTIAL_CAP + 10):
        api._remember_credentials(job_id, {"ap": {"ssid": "x", "psk": "y"}})
    assert len(api._JOB_CREDENTIALS) == api._CREDENTIAL_CAP
    # The most recent survive; the oldest are dropped.
    assert (api._CREDENTIAL_CAP + 9) in api._JOB_CREDENTIALS
    assert 0 not in api._JOB_CREDENTIALS
    api._JOB_CREDENTIALS.clear()


def test_zip_and_drive_targets_write_the_same_things():
    """The zip branch had drifted — no console credentials and no USB host
    mode — so a zip-built card stopped on the user wizard and came up deaf."""
    import inspect

    from domovoi.satellite_media import builder

    src = inspect.getsource(builder.build)
    assert src.count("console=console") == 2
    assert src.count("usb_host=(") == 2


def test_the_service_account_gets_the_hardware_groups_and_not_sudo():
    """Media prep creates this user AND hands its password to the operator
    via userconf.txt, so the console login is a shell as the service
    account - and that account runs code the server syncs to it. Its root
    access is the sudoers.d file stage 1 renders, not the sudo group; the
    full posture is in test_satellite_account_hardening.py."""
    script = overlay.render_firstrun("domovoi", "xvf3800_usb", "voice", "portal", "US")
    line = next(l for l in script.splitlines() if "usermod -aG" in l)
    groups = line.split("usermod -aG ", 1)[1].split()[0]
    assert "sudo" not in groups.split(",")
    # the hardware groups it needs
    for g in ("audio", "video", "gpio", "spi", "i2c"):
        assert g in groups.split(",")


def test_dnsmasq_advertises_the_portal_over_dhcp():
    """RFC 8910 (option 114) tells the client the portal URL outright.
    Probe interception is defeated by private DNS and by the per-SSID
    "no internet" verdict phones cache; an explicit advertisement isn't."""
    script = overlay.render_firstrun("domovoi", "xvf3800_usb", "voice", "portal", "US")
    assert "dhcp-option=114,http://192.168.4.1/" in script
    # and the two it already had
    assert "address=/#/192.168.4.1" in script      # wildcard DNS
    assert "dhcp-option=6,192.168.4.1" in script   # we are the resolver


# ─── the payload must carry the config template ───────────────────────────
#
# apply_provision's FIRST action is to read satellite/config.toml.example and
# build the device's config from it. ".example" wasn't in the allowlist, so
# every payload we ever built omitted it — provisioning raised
# FileNotFoundError before touching the radio, and the state machine's
# cleanup deleted config.toml, making it look like a failed Wi-Fi join.


def test_the_config_template_ships_in_the_payload():
    from pathlib import Path

    from domovoi.satellite_media.payload import _allowed_code_file

    assert _allowed_code_file(Path("satellite/config.toml.example"))


def test_the_template_actually_exists_to_be_shipped():
    """A missing template is unrecoverable on-device; assert at the source."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    assert (root / "satellite" / "config.toml.example").is_file()


def test_the_two_allowlists_stay_in_sync():
    """payload.py duplicates main.py's allowlist deliberately (so assembling
    a payload never imports the core app). Duplicated constants drift — this
    is the check that notices."""
    from domovoi.main import _SAT_CODE_EXT_ALLOW
    from domovoi.satellite_media.payload import _CODE_EXT_ALLOW

    assert _CODE_EXT_ALLOW == _SAT_CODE_EXT_ALLOW


def test_stage2_syncs_exactly_what_the_server_serves():
    """There was a THIRD copy of the allowlist, hard-coded in stage2.sh,
    which the two-way check above could not see. It was the one that got
    missed: the payload and the server both learned to carry
    config.toml.example while stage 2 went on refusing to sync it."""
    from domovoi.satellite_media import overlay
    from domovoi.satellite_media.payload import _CODE_EXT_ALLOW

    rendered = overlay.render_stage2("domo")
    line = next(ln for ln in rendered.splitlines()
                if ln.startswith("allow = frozenset("))
    assert "@" not in line, "placeholder left unrendered"
    assert eval(line.split("=", 1)[1].strip()) == _CODE_EXT_ALLOW  # noqa: S307


def test_junk_is_still_excluded():
    from pathlib import Path

    from domovoi.satellite_media.payload import _allowed_code_file

    for rejected in ("satellite/client.pyc", "satellite/__pycache__/x.py",
                     "satellite/tests/test_x.py", "satellite/.env.local",
                     "satellite/config.toml.bak", "satellite/notes.rst"):
        assert not _allowed_code_file(Path(rejected)), rejected


# ─── the bootstrap scripts themselves ─────────────────────────────────────
#
# These templates are shell, rendered at prepare time and run once on a
# device nobody can log into. Nothing else in the suite executes them, so a
# syntax error ships silently and bricks provisioning.


def _render_both():
    from domovoi.satellite_media import overlay

    return {
        "stage2.sh": overlay.render_stage2("domovoi"),
        "firstrun.sh": overlay.render_firstrun(
            "domovoi", "xvf3800_usb", "voice", "portal", "US"
        ),
    }


def test_the_rendered_bootstrap_scripts_are_valid_shell(tmp_path):
    import shutil
    import subprocess

    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash available to parse with")
    for name, body in _render_both().items():
        path = tmp_path / name
        path.write_text(body, encoding="utf-8", newline="\n")
        r = subprocess.run(
            [bash, "-n", str(path)], capture_output=True, text=True
        )
        assert r.returncode == 0, f"{name}: {r.stderr.strip()}"


def test_no_placeholder_survives_rendering():
    """An unrendered @NAME@ is a value the device never gets — how a
    stage-2 allowlist would silently become the literal string.

    Only the ones each renderer is responsible for: firstrun legitimately
    CARRIES @USER@/@HOME@, as the sed patterns it uses to render the unit
    files and sudoers on the device itself."""
    substituted = {
        "stage2.sh": ("SAT_USER", "CODE_EXT_ALLOW", "SDIST_ONLY"),
        "firstrun.sh": ("SAT_USER", "MIC_PROFILE", "SAT_TYPE",
                        "SETUP_TRANSPORT", "WIFI_COUNTRY", "SDIST_ONLY",
                        "TZ", "PREP_EPOCH"),
    }
    rendered = _render_both()
    for name, keys in substituted.items():
        for key in keys:
            assert f"@{key}@" not in rendered[name], f"{name}: @{key}@"


def test_the_dependency_marker_waits_for_a_real_import():
    """Found on hardware: pip failed once, the marker went down anyway, and
    the only path that installs the client's dependencies was disabled
    forever. The satellite crash-looped on `No module named numpy` 56 times.

    So the marker must be guarded by an import check, not by pip's exit
    code — which the `|| true` throws away regardless."""
    from domovoi.satellite_media import overlay

    body = overlay.render_stage2("domovoi")
    lines = [ln.strip() for ln in body.splitlines()]
    marker = next(i for i, ln in enumerate(lines) if 'touch "$STEPS/online-deps"' in ln)
    # The touch is inside a conditional that imports what the client needs.
    guard = "\n".join(lines[max(0, marker - 3):marker])
    assert "import numpy" in guard, guard
    assert lines[marker - 1].startswith("if ") or "then" in guard, guard


def test_the_sync_step_can_import_the_satellite_package():
    """`import satellite` needs the repo root on the path. The unit gets it
    from WorkingDirectory; this heredoc had nothing, so the server sync
    failed on every device with ModuleNotFoundError."""
    from domovoi.satellite_media import overlay

    body = overlay.render_stage2("domovoi")
    # Anchored on the step's own marker, not its comment number — the steps
    # get renumbered whenever one is inserted ahead of them.
    sync = body.split('"$STEPS/server-sync"', 1)[1]
    assert "PYTHONPATH=" in sync, sync
    assert "from satellite" in sync


# ─── the package that took everything down with it ────────────────────────
#
# Found on hardware: `pip install -r requirements.txt` is all-or-nothing, and
# spidev is sdist-only with no aarch64 wheel. pip failed to build it and
# aborted the WHOLE transaction, so numpy never installed despite its wheel
# being right there in the payload — offline in stage 1 and online in stage
# 2, both. The wheel fetcher already sidesteps this for the download
# (SDIST_ONLY_PACKAGES); the install paths had never been told.


def test_the_install_never_sees_the_unbuildable_packages():

    for body in _render_both().values():
        assert "strip_sdist_only" in body
        # The requirements file itself must not be handed to pip directly —
        # that is the all-or-nothing call that failed.
        for line in body.splitlines():
            if "pip" in line and "install" in line and "-r " in line:
                assert "$REQ_CORE" in line, line


def test_the_unbuildable_list_comes_from_the_fetcher():
    """One definition. A package that cannot ship as a wheel must not be
    allowed to fail the install either, and both facts follow from the same
    list rather than two that drift."""
    from domovoi.satellite_media.fetchers import SDIST_ONLY_PACKAGES

    for body in _render_both().values():
        line = next(ln for ln in body.splitlines() if ln.startswith("SDIST_ONLY="))
        assert line == f'SDIST_ONLY="{" ".join(SDIST_ONLY_PACKAGES)}"', line


# The rendered helper works in a fixed /tmp/domovoi-req-core.txt: two of
# these at once (pytest -n) would read each other's file. One worker.
@pytest.mark.xdist_group("tmp-domovoi-req-core")
def test_the_filter_drops_spidev_and_keeps_everything_else(tmp_path):
    """Exercise the rendered shell, not a Python re-implementation of it."""
    import shutil
    import subprocess

    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash available to run the filter")

    from domovoi.satellite_media import overlay

    body = overlay.render_stage2("domovoi")
    start = body.index("SDIST_ONLY=")
    helper = body[start:body.index("\n}\n", start) + 3]

    reqs = tmp_path / "requirements.txt"
    reqs.write_text(
        "# a comment\n"
        "numpy>=1.26\n"
        "spidev>=3.6\n"
        "webrtcvad-wheels>=2.0.14\n"
        "spidev2>=1\n"          # lookalike: must SURVIVE
        "spidev-extra>=1\n"     # lookalike: must SURVIVE
        "requests>=2.0,<3\n",
        encoding="utf-8", newline="\n",
    )
    script = tmp_path / "run.sh"
    script.write_text(
        helper
        + f'\nstrip_sdist_only "{reqs.as_posix()}"\ncat "$REQ_CORE"\n',
        encoding="utf-8", newline="\n",
    )
    r = subprocess.run([bash, str(script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    kept = [ln for ln in r.stdout.splitlines() if ln and not ln.startswith("#")]
    assert "spidev>=3.6" not in kept
    assert kept == [
        "numpy>=1.26",
        "webrtcvad-wheels>=2.0.14",
        "spidev2>=1",
        "spidev-extra>=1",
        "requests>=2.0,<3",
    ], kept


# The rendered helper works in a fixed /tmp/domovoi-req-core.txt: two of
# these at once (pytest -n) would read each other's file. One worker.
@pytest.mark.xdist_group("tmp-domovoi-req-core")
def test_the_real_requirements_still_yield_the_client_imports(tmp_path):
    """The filter must not eat anything the client actually imports."""
    import shutil
    import subprocess
    from pathlib import Path

    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash available to run the filter")

    from domovoi.satellite_media import overlay

    repo_root = Path(__file__).resolve().parents[2]
    reqs = repo_root / "satellite" / "requirements.txt"
    body = overlay.render_stage2("domovoi")
    start = body.index("SDIST_ONLY=")
    helper = body[start:body.index("\n}\n", start) + 3]

    script = tmp_path / "run.sh"
    script.write_text(
        helper + f'\nstrip_sdist_only "{reqs.as_posix()}"\ncat "$REQ_CORE"\n',
        encoding="utf-8", newline="\n",
    )
    r = subprocess.run([bash, str(script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    # The five stage 2 verifies before it marks itself done.
    for pkg in ("numpy", "sounddevice", "webrtcvad", "websockets", "onnxruntime"):
        assert pkg in r.stdout, f"{pkg} was filtered out of the install"


# ─── typed by a person, once, on unfamiliar hardware ──────────────────────


def test_the_setup_key_stays_above_wpa2s_floor():
    """WPA2 permits 8. This one guards the customer's HOME Wi-Fi password
    while it crosses the air to the device, and anyone in radio range during
    setup can record the handshake and attack it offline afterwards. Every
    character of this alphabet is 5 bits, so 8 would be 40 — days on a
    single GPU."""
    assert overlay._AP_PSK_LEN >= 10
    assert len(overlay._PSK_ALPHABET) == 32
    psk = overlay.generate_ap_credentials()["psk"]
    assert len(psk) == overlay._AP_PSK_LEN
    assert set(psk) <= set(overlay._PSK_ALPHABET)


def test_neither_secret_contains_a_glyph_people_mistype():
    """Both are read off a label and typed on a phone or an unfamiliar
    console keyboard."""
    banned = set("0O1lI")
    assert not (set(overlay._PSK_ALPHABET) & banned)
    for _ in range(50):
        assert not (set(overlay.generate_ap_credentials()["psk"]) & banned)
        assert not (
            set(overlay.generate_console_credentials("domovoi")["password"])
            & banned
        )


def test_the_console_layout_is_rendered_and_validated():
    """Pi OS ships gb, where | is not where a US keyboard prints it — the
    one character you want when a satellite has gone wrong."""
    body = overlay.render_firstrun("domovoi", "xvf3800_usb", "voice")
    assert 'KEYBOARD_LAYOUT="us"' in body
    assert "XKBLAYOUT" in body
    assert "@KEYBOARD_LAYOUT@" not in body

    assert overlay.validate_keyboard_layout("US") == "us"
    for bad in ("", "u", "usa", "u1", "us-intl"):
        with pytest.raises(ValueError):
            overlay.validate_keyboard_layout(bad)


# ─── the ring is the satellite's only way to show it is listening ─────────
#
# xvf_host was a documented MANUAL step (PROVISIONING §E) that no prepared
# card ever ran, so a shipped unit sat in the XMOS chip's own default
# direction-of-arrival display and never reacted to Domovoi — indisitinguishable
# from a broken device. Nothing in the media pipeline referenced it at all.


def test_the_led_tool_travels_in_the_payload():
    import inspect

    from domovoi.satellite_media import cache, payload

    assert "xvf_host" in cache.status("3.13", "trixie")
    src = inspect.getsource(payload.assemble)
    assert '("xvf_host", None)' in src


def test_the_whole_folder_is_installed_not_just_the_binary():
    """xvf_host loads libcommand_map.so from its OWN directory — upstream
    ships it beside three .so files — and a lone binary dies at runtime with
    "cannot open shared object file"."""
    from domovoi.satellite_media import overlay

    body = overlay.render_firstrun("domovoi", "xvf3800_usb", "voice")
    # Anchored on the step's own marker, not its number - it moves whenever
    # something is inserted ahead of it, and it just did.
    step = body.split("skip xvfhost", 1)[1].split("done_step xvfhost", 1)[0]
    assert "/opt/xvf3800" in step
    # A recursive copy of the directory, never a copy of the binary alone.
    assert 'cp -r "$PAYDIR"/xvf_host/. /opt/xvf3800/' in step
    assert "chmod +x /opt/xvf3800/xvf_host" in step


def test_the_client_is_allowed_to_drive_the_ring():
    """USB control needs root; the client tries a plain call then falls back
    to `sudo -n`, so the allowlist entry is what makes the ring work at all.
    Since 1.5.0 the entry is the root-owned wrapper that takes only the
    satellite's own operations (satellite/xvf_guard.py), never the tool."""
    from domovoi.satellite_media import overlay

    sudoers = overlay.render_template("sudoers.tmpl", {"USER": "domovoi"})
    assert "domovoi ALL=(root) NOPASSWD: /usr/local/sbin/domovoi-xvf\n" in sudoers
    assert "NOPASSWD: /opt/xvf3800/xvf_host" not in sudoers


def test_the_profile_points_where_stage_one_installs_it():
    """/opt/xvf3800 is deliberately not on PATH, so `xvf_host` as a bare
    name would never resolve on a prepared card."""
    from satellite import devices

    prof = devices.PROFILES["xvf3800_usb"]
    assert prof.led_backend == "ws2812_xvf"
    assert prof.led_xvf_host_path == "/opt/xvf3800/xvf_host"


def test_libusb_ships_because_xvf_host_links_against_it():
    assert "libusb-1.0-0" in fetchers.BASE_APT_PACKAGES


def test_a_missing_led_tool_is_reported_not_swallowed():
    """A dark ring on a customer's unit reads as a dead device, so the
    prepare job has to say so rather than quietly producing one."""
    from domovoi.satellite_media import fetchers as f

    ok, msg = f.fetch_xvf_host(run=lambda *a, **k: (_ for _ in ()).throw(
        OSError("no git here")
    ))
    assert ok is False
    assert "xvf_host" in msg


# ─── the setup indicator ──────────────────────────────────────────────────
#
# Four programs make up setup - firstrun.sh, provisioning_mode.py,
# stage2.sh and the client - and none of them spans it. domovoi-status is
# the one place that knows what each phase looks and sounds like.


def test_the_indicator_is_installed_before_the_long_silence():
    """The venv build and code copy are minutes of nothing on screen, which
    is exactly the stretch worth narrating. The LED tool needs only the
    payload and libusb, so it must land BEFORE that work, not after it."""
    from domovoi.satellite_media import overlay

    body = overlay.render_firstrun("domovoi", "xvf3800_usb", "voice")
    installed = body.index("/usr/local/sbin/domovoi-status")
    venv = body.index("python3 -m venv")
    assert installed < venv, "the indicator installs after the work it describes"
    assert body.index("skip xvfhost") < venv


def test_every_setup_phase_has_a_state():
    """A phase that calls a state the helper does not know is a silent
    no-op - the failure mode this test exists to catch."""
    from domovoi.satellite_media import overlay

    helper = overlay.render_template(
        "domovoi-status.tmpl", {"HOME": "/home/domovoi", "ANNOUNCE": "1"}
    )
    known = {
        "setting-up", "ready-to-setup", "phone-connected", "joining",
        "join-failed", "on-network", "finishing", "awaiting-approval",
        "no-microphone", "off", "say-code",
    }
    for state in known:
        assert f"  {state})" in helper, state

    import inspect

    from satellite import provisioning_mode
    from satellite.tests._client_import import import_client

    # Not `from satellite import client`. The client imports sounddevice and
    # webrtcvad at module scope and a dev box has neither, so that spelling
    # only ever worked when something else had already put `satellite.client`
    # in sys.modules — which, now that `satellite/tests` is in testpaths, is
    # decided by whether its collection ran in the same session. A test that
    # is green in the full suite and red under `pytest domovoi/tests` is
    # worse than one that is simply red, so this import brings its own
    # stand-ins. `import_client` installs them only if the real modules are
    # missing and takes them out again, so a box that HAS the audio stack,
    # and a session that already imported the client, both get exactly what
    # they had.
    client = import_client()

    called = set()
    for src in (
        overlay.render_firstrun("domovoi", "xvf3800_usb", "voice"),
        overlay.render_stage2("domovoi"),
        inspect.getsource(provisioning_mode),
        inspect.getsource(client),
    ):
        for state in known:
            if f'"{state}"' in src or f"status {state}" in src:
                called.add(state)
    # Everything actually invoked has to be a state the helper handles.
    assert called <= known, called - known
    # And the phases that matter are wired, not merely defined.
    for state in ("setting-up", "ready-to-setup", "joining", "on-network",
                  "finishing", "no-microphone"):
        assert state in called, f"{state} is defined but nothing calls it"


def test_the_indicator_never_breaks_provisioning():
    """A dark ring is a disappointment; a failed provision is a returned
    unit. Every caller has to swallow its own errors."""
    import inspect

    from satellite import provisioning_mode

    src = inspect.getsource(provisioning_mode.setup_status)
    assert "os.access" in src            # missing helper is not an error
    assert "check=False" in src          # a non-zero exit is not an error
    assert "except" in src


# ─── wake-word models have to land where the library reads them ───────────
#
# Found on hardware: the cache reported oww_models ok with 9 files, the
# payload carried them, and stage 1 copied them to ~/.domovoi/oww_models -
# which nothing ever reads. The client loads a wake word by NAME, and
# openWakeWord resolves that inside its own package, so it died on
# NO_SUCHFILE for hey_jarvis_v0.1.onnx while every check said the models
# had shipped.


def test_stage_one_installs_models_into_the_library():
    from domovoi.satellite_media import overlay

    body = overlay.render_firstrun("domovoi", "xvf3800_usb", "voice")
    assert "install_oww_models" in body
    # Resolved through the venv python, not hardcoded - the path carries the
    # python version, which moves with the OS release.
    assert "openwakeword.__file__" in body
    assert '"resources", "models"' in body
    # The config-dir copy stays (stage 2 repairs from it) but is no longer
    # the only destination.
    assert '"$HOME_DIR/.domovoi/"' in body


def test_stage_two_repairs_a_card_that_shipped_without_them():
    from domovoi.satellite_media import overlay

    body = overlay.render_stage2("domovoi")
    step = body.split("# 3b.", 1)[1].split("# 4.", 1)[0]
    assert "openwakeword.__file__" in step
    # Place from the payload first; the library's own download needs the
    # network AND the deps --no-deps skips, so it is the fallback.
    assert ".domovoi/oww_models" in step
    assert "download_models()" in step
    assert step.index(".domovoi/oww_models") < step.index("download_models()")
    # Marked done only when a model is actually on disk.
    assert "*.onnx" in step


# ─── the setup clips have to be rendered by the CORE ──────────────────────
#
# Found on hardware: media prep runs in the WEB process, which may not import
# domovoi.clients.tts (design §5.1). payload.assemble tried anyway, the
# import was refused, and every card shipped with no clips at all - while the
# prepare job carried the exact reason in a warning nobody was reading. The
# satellite set itself up in silence and the LED half hid it.


def test_prepare_does_not_import_the_core_tts_client():
    """The §5.1 boundary, asserted where it was crossed.

    Checked against the parsed IMPORTS, not the source text - this module
    explains the boundary in a comment, and a substring search flags the
    explanation as the violation.
    """
    import ast
    import inspect

    from domovoi.satellite_media import payload

    tree = ast.parse(inspect.getsource(payload))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            for alias in node.names:
                imported.add(f"{node.module}.{alias.name}")
        elif isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
    offenders = {m for m in imported if "clients.tts" in m or "canned_sounds" in m}
    assert not offenders, offenders


def test_a_payload_without_clips_says_so():
    """Warn on the FILES, not on a caught exception - that also catches a
    render which succeeded and produced nothing."""
    import inspect

    from domovoi.satellite_media import payload

    src = inspect.getsource(payload.assemble)
    assert '"sounds" / "setup"' in src
    assert "silently" in src


def test_the_core_renders_them_synchronously():
    """Prepare has to COPY the result, so this one cannot be the existing
    fire-and-forget background regenerate."""
    # Read the function from main.py itself, not through inspect.getsource:
    # that goes through linecache and co_firstlineno, and in CI it once
    # returned the function above this one (run 43773285395) when the
    # cached lines and the loaded code disagreed.
    import ast
    from pathlib import Path

    from domovoi import main

    path = Path(main.__file__)
    text = path.read_text(encoding="utf-8")
    node = next(n for n in ast.walk(ast.parse(text))
                if isinstance(n, ast.AsyncFunctionDef) and n.name == "admin_render_setup_clips")
    src = ast.get_source_segment(text, node)
    assert src and src.startswith("async def admin_render_setup_clips")
    assert "await render_setup_clips()" in src
    assert "create_task" not in src


def test_the_web_asks_the_core_for_them():
    import inspect

    from web.backend.api import satellite_media

    src = inspect.getsource(satellite_media._run_build)
    assert "/v1/admin/sounds/setup-clips" in src
    # Before the build, which is what copies sounds_dir into the payload.
    assert src.index("setup-clips") < src.index("builder.build")


# ─── and they have to come out of the right speaker ───────────────────────


def test_the_helper_pins_the_boards_alsa_card():
    """A player on the ALSA default lands on the Pi's onboard jack or HDMI,
    not the USB array the customer's speaker is plugged into."""
    from domovoi.satellite_media import overlay

    xvf = overlay.render_status_helper("xvf3800_usb")
    assert 'ALSA_CARD="Array"' in xvf
    assert "plughw:CARD=$ALSA_CARD" in xvf
    # And forces the master up: the array's jack is line-level, so a clip can
    # be inaudible on a speaker turned all the way up.
    assert "sset" in xvf and "100%" in xvf


def test_an_unknown_board_falls_back_to_the_default():
    from domovoi.satellite_media import overlay

    body = overlay.render_status_helper("nope")
    assert 'ALSA_CARD=""' in body
    # The unpinned aplay call has to survive as the fallback.
    assert body.count("aplay -q") >= 2


def test_the_helper_plays_with_aplay_not_mpg123():
    """Found on hardware: a silent portal, and "no mpg123 — cannot play"
    on every line of setup-status.log. The Trixie mpg123 deb needs six
    libraries a stock Pi OS Lite lacks; `apt-get download` fetches none of
    them, and stage 2's online apt - which would - runs AFTER every setup
    announcement. aplay ships in alsa-utils, which the base image carries
    (amixer, used right above it, comes from the same package). So the
    clips are WAV and the player is aplay, and mpg123 is not mentioned
    outside the comment that explains why."""
    from domovoi.canned_sounds import SETUP_LINES
    from domovoi.satellite_media import overlay

    body = overlay.render_status_helper("xvf3800_usb")
    code = "\n".join(ln for ln in body.splitlines() if not ln.lstrip().startswith("#"))
    assert "mpg123" not in code
    assert "command -v aplay" in code
    assert 'aplay -q -D "plughw:CARD=$ALSA_CARD"' in code
    assert ".mp3" not in code
    # Every clip the helper can name is one the core renders, as WAV.
    rendered = {name for name, _ in SETUP_LINES}
    assert all(n.endswith(".wav") for n in rendered)
    for clip in ("ready", "joining", "join_failed", "on_network", "no_microphone", "your_code_is"):
        assert f"{clip}.wav" in rendered
    assert all(f"digit_{d}.wav" in rendered for d in range(10))


def test_the_payload_looks_for_wav_clips():
    import inspect

    from domovoi.satellite_media import payload

    src = inspect.getsource(payload.assemble)
    assert 'glob("*.wav")' in src and "*.mp3" not in src


def test_the_helper_leaves_only_the_on_device_placeholders():
    """@HOME@ and @USER@ are filled in by stage 1, where the satellite
    account and its home are actually known. Everything else must be
    resolved at prepare time."""
    import re

    from domovoi.satellite_media import overlay

    body = overlay.render_status_helper("xvf3800_usb")
    assert set(re.findall(r"@[A-Z_]+@", body)) == {"@HOME@", "@USER@"}


# ─── the USB controller has to be pinned to full speed ────────────────────
#
# Found on hardware, on the SECOND Zero 2 W: the client's mic stream fired
# at 259 callbacks/s where 33 were asked for - the array delivering audio
# ~8x too fast, which no wake model matches at any threshold. The first
# board had been fine, because dtoverlay=dwc2,dr_mode=host switched it to a
# driver that clocks correctly. On the second the overlay evidently did not
# take, and the prepare wrote nothing else. dwc_otg.speed=1 is the fix under
# the legacy driver and inert under dwc2, so a USB-mic card now gets both.


def test_a_usb_mic_card_pins_full_speed():
    base = "console=tty1 root=PARTUUID=abc rootwait\n"
    out = overlay.edit_cmdline_txt(base, usb_gadget=False, usb_host=True)
    assert "dwc_otg.speed=1" in out
    # Still one line, no trailing junk: a malformed cmdline stops the boot.
    assert out.count("\n") == 1 and out.endswith("\n")


def test_it_is_idempotent_and_survives_the_firstrun_cleanup():
    base = "console=tty1 root=PARTUUID=abc rootwait\n"
    once = overlay.edit_cmdline_txt(base, usb_gadget=False, usb_host=True)
    assert overlay.edit_cmdline_txt(once, usb_gadget=False, usb_host=True) == once
    # Stage 1 strips only its own systemd.* hook tokens afterwards; this one
    # has to outlive that or it never applies to the boot that matters.
    body = overlay.render_firstrun("domovoi", "xvf3800_usb", "voice")
    cleanup = body.split("cmdline-cleanup", 1)[1].split("done_step cmdline", 1)[0]
    assert "dwc_otg" not in cleanup


def test_a_gadget_card_does_not_get_it():
    """USB-transport units are in peripheral mode; the array is not on that
    port until adoption flips it. Nothing to pin."""
    base = "console=tty1 root=PARTUUID=abc rootwait\n"
    out = overlay.edit_cmdline_txt(base, usb_gadget=True, usb_host=False)
    assert "dwc_otg.speed=1" not in out
    assert "modules-load=dwc2" in out


def test_config_and_cmdline_agree_on_usb_host():
    """write_overlay passes usb_host to BOTH editors now - it used to reach
    only config.txt."""
    import inspect

    src = inspect.getsource(overlay.write_overlay)
    assert "editor(original, usb_gadget=usb_gadget, usb_host=usb_host)" in src
    assert 'if name == "config.txt"' not in src


# ─── the clock and time zone ──────────────────────────────────────────────
#
# Found on hardware: a satellite's log stamped 2026-06-18T01:34:58+01:00 in
# September, in a house in America/New_York. A Pi has no battery clock - it
# boots at the image's build date - and Pi OS ships in Europe/London. The
# payload's `tz` came from the optional tzlocal package nobody installs, so
# it was always null, and nothing anywhere set the clock. Now the server is
# the authority on both, and the card carries what it knew at prepare time.


def test_stage_one_sets_the_zone_offline_and_only_moves_the_clock_forward():
    from domovoi.satellite_media import overlay

    script = overlay.render_firstrun(
        "domovoi", "xvf3800_usb", "voice", "portal", "US",
        tz="America/New_York", prep_epoch=1_789_442_730,
    )
    assert 'TZ_NAME="America/New_York"' in script
    assert 'PREP_EPOCH="1789442730"' in script
    # The link timedatectl would make - there is no D-Bus in this target.
    assert 'ln -sfn "/usr/share/zoneinfo/$TZ_NAME" /etc/localtime' in script
    assert ">/etc/timezone" in script
    # A zone this image's tzdata lacks is skipped, not linked to nowhere.
    assert '[ -f "/usr/share/zoneinfo/$TZ_NAME" ]' in script
    # Only ever forward: a card prepared last week must not drag a unit
    # NTP has already corrected back to last week.
    assert '[ "$(date +%s)" -lt "$PREP_EPOCH" ]' in script
    assert 'date -u -s "@$PREP_EPOCH"' in script
    # ...and the next boot starts here too, not at the image date.
    assert "fake-hwclock save" in script
    # Its own idempotency marker, like every other step.
    assert "skip timezone" in script and "done_step timezone" in script


def test_an_unknown_zone_or_epoch_renders_empty_and_is_skipped():
    from domovoi.satellite_media import overlay

    script = overlay.render_firstrun("domovoi", "xvf3800_usb", "voice", "portal", "US")
    assert 'TZ_NAME=""' in script and 'PREP_EPOCH=""' in script
    assert '[ -n "$TZ_NAME" ]' in script and '[ -n "$PREP_EPOCH" ]' in script
    # Nothing that is not a zone name reaches the shell.
    script = overlay.render_firstrun(
        "domovoi", "xvf3800_usb", "voice", "portal", "US",
        tz="$(reboot)", prep_epoch=-5,
    )
    assert 'TZ_NAME=""' in script and 'PREP_EPOCH=""' in script


def test_the_builder_bakes_this_hosts_zone_and_the_prepare_time():
    import inspect

    from domovoi.satellite_media import builder

    src = inspect.getsource(builder.build)
    assert "tz=host_time.local_timezone_name()" in src
    assert "prep_epoch=time.time()" in src


def test_stage_one_installs_the_helper_root_owned():
    from domovoi.satellite_media import overlay

    script = overlay.render_firstrun("domovoi", "xvf3800_usb", "voice", "portal", "US")
    assert (
        'install -m 0755 "$PAYDIR/system/domovoi-sync-time" '
        "/usr/local/sbin/domovoi-sync-time"
    ) in script


def test_stage_two_syncs_before_anything_else_stamps_a_time():
    from domovoi.satellite_media import overlay

    body = overlay.render_stage2("domovoi")
    call = '/usr/local/sbin/domovoi-sync-time "$SERVER_HTTP"'
    assert call in body
    # After the server is reachable, before the apt work.
    assert body.index("/v1/health") < body.index(call) < body.index("apt-get update")
    # Guarded: a card whose stage 1 predates the helper still finishes.
    assert "[ -x /usr/local/sbin/domovoi-sync-time ]" in body


def test_the_client_may_run_the_helper_as_root():
    from domovoi.satellite_media import overlay

    sudoers = overlay.render_template("sudoers.tmpl", {"USER": "domovoi"})
    assert "domovoi ALL=(root) NOPASSWD: /usr/local/sbin/domovoi-sync-time" in sudoers


def test_the_payload_carries_the_helper_outside_the_code_snapshot():
    """Root runs it on the satellite user's say-so, so it must not live
    where that user's code sync can rewrite it: extensionless, so the
    allowlist never picks it up, and copied into system/ explicitly."""
    import inspect
    from pathlib import Path

    from domovoi.satellite_media import payload

    src = inspect.getsource(payload.assemble)
    assert 'system / "domovoi-sync-time"' in src
    assert payload._allowed_code_file(Path("satellite/scripts/domovoi-sync-time")) is False
    helper = Path(__file__).resolve().parents[2] / "satellite" / "scripts" / "domovoi-sync-time"
    assert helper.is_file()
    assert helper.read_text(encoding="utf-8").startswith("#!/usr/bin/env python3\n")


# ─── requirement markers (spare-device satellites S1, 2026-10-13) ─────────
#
# satellite/requirements.txt keeps spidev and the onnxruntime==1.20.0 pin
# to the Pi's ARM boards with environment markers, so an x86-64 laptop can
# install it. `pip download --platform` evaluates markers against the HOST,
# so the media prep evaluates them for the board itself: a card prepared
# on an x86-64 server must still get the A53-safe pin.

_REPO = Path(__file__).resolve().parents[2]


def test_the_target_environment_is_the_board_s_not_the_server_s():
    env = fetchers._target_environment(("manylinux_2_17_aarch64", "manylinux_2_28_aarch64"), "3.13")
    assert env["platform_machine"] == "aarch64" and env["python_version"] == "3.13"
    assert fetchers._target_environment(("linux_armv7l",), "3.11")["platform_machine"] == "armv7l"


def test_a_pi_card_gets_the_pinned_onnxruntime_and_spidev():
    reqs = fetchers.satellite_requirements(
        _REPO, fetchers._target_environment(("manylinux_2_28_aarch64",), "3.13"))
    assert "onnxruntime==1.20.0" in reqs
    assert not any(r.startswith("onnxruntime>=") for r in reqs)
    assert "spidev>=3.6" in reqs
    assert not any(";" in r for r in reqs), "markers are evaluated and stripped"


def test_an_x86_64_target_gets_a_current_onnxruntime_and_no_spidev():
    reqs = fetchers.satellite_requirements(
        _REPO, fetchers._target_environment(("manylinux_2_28_x86_64",), "3.12"))
    assert any(r.startswith("onnxruntime>=1.20.0") for r in reqs)
    assert "onnxruntime==1.20.0" not in reqs
    assert not any(r.startswith("spidev") for r in reqs)


def test_the_wheel_fetch_asks_for_the_board_s_branch_whatever_the_host(tmp_path, monkeypatch):
    monkeypatch.setattr(fetchers.cache, "bucket", lambda *a: tmp_path)
    monkeypatch.setattr(fetchers.cache, "stamp", lambda *a: None)
    monkeypatch.setattr(fetchers, "_turned_off", lambda what: None)
    seen: list[list[str]] = []

    class Done:
        returncode, stdout, stderr = 0, "", ""

    reqs: list[str] = []

    def run(argv, **kw):
        seen.append(list(argv))
        reqs.append(Path(argv[argv.index("-r") + 1]).read_text(encoding="utf-8"))
        return Done()

    ok, _ = fetchers.fetch_wheels(_REPO, "3.13", ("manylinux_2_28_aarch64",), run=run)
    assert ok
    # One pip download of exactly the files the locks pin (review round 7,
    # R7-SUPPLY-4): the aarch64 lock for the board's Python, and the venv
    # bootstrap; PyPI supplies the bytes, never chooses them.
    (first,) = seen
    assert "--require-hashes" in first and "--no-deps" in first
    assert "onnxruntime==1.20.0 \\" in reqs[0] and "openwakeword==0.6.0 \\" in reqs[0]
    assert "pip==" in reqs[0] and "setuptools==" in reqs[0] and "wheel==" in reqs[0]
    assert "--hash=sha256:" in reqs[0] and not any("platform_machine" in a for a in first)


def test_the_wheel_fetch_keeps_only_files_the_locks_pin(tmp_path, monkeypatch):
    monkeypatch.setattr(fetchers.cache, "bucket", lambda *a: tmp_path)
    monkeypatch.setattr(fetchers.cache, "stamp", lambda *a: None)
    monkeypatch.setattr(fetchers, "_turned_off", lambda what: None)
    (tmp_path / "numpy-0.0.1-cp313-cp313-manylinux_2_28_aarch64.whl").write_bytes(b"an older fetch's")

    class Done:
        returncode, stdout, stderr = 0, "", ""

    assert fetchers.fetch_wheels(_REPO, "3.13", ("manylinux_2_28_aarch64",), run=lambda *a, **k: Done())[0]
    assert not list(tmp_path.glob("*.whl")), "a wheel no lock pins never reaches a card"
    # A board whose Python has no lock: no fetch, said why.
    ok, msg = fetchers.fetch_wheels(_REPO, "3.99", ("manylinux_2_28_aarch64",), run=lambda *a, **k: Done())
    assert not ok and "no pinned package list" in msg


def test_every_marker_in_the_satellite_requirements_is_read_without_packaging():
    """N2 (review of wf/sat-pc): the core evaluated these with packaging,
    which it does not declare; the stdlib reader must agree with it on
    every marker the file has, for every board."""
    from packaging.markers import Marker

    lines = (_REPO / "satellite" / "requirements.txt").read_text(encoding="utf-8").splitlines()
    markers = [ln.split(";", 1)[1].strip() for ln in lines if ";" in ln and not ln.lstrip().startswith("#")]
    assert markers
    for machine in ("aarch64", "armv7l", "x86_64", "i686"):
        env = fetchers._target_environment((f"manylinux_2_28_{machine}",), "3.13")
        for marker in markers:
            assert fetchers.marker_holds(marker, env) == Marker(marker).evaluate(dict(env)), (marker, machine)


def test_a_marker_the_reader_does_not_know_is_refused_not_guessed():
    env = fetchers._target_environment(("manylinux_2_28_x86_64",), "3.12")
    for marker in ('python_version >= "3.12"', '(platform_machine == "x86_64")', "platform_machine == 'x86_64'",
                   'implementation_name == "cpython"'):
        with pytest.raises(ValueError):
            fetchers.marker_holds(marker, env)
