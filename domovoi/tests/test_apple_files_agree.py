"""The Apple apps' names, words and pins against the files they copy.

These were Swift tests (ios/Packages/DomovoiKit/Tests, mac/tests) that only
compared text across files: the server, the dashboard, the Windows and Linux
installers, the phone's vendored Tor library and the Mac package's own files.
They run here, on Ubuntu, in the ordinary test job whenever either side
changes. What the Swift code does with these values is still the Swift tests'.
The iPhone's words against the Android app's are in
``test_ios_words_match_android.py``.

DB-free.
"""

from __future__ import annotations

import os
import plistlib
import re

from domovoi.tests.apple_source import read
from domovoi.tests.swift_constants import REPO, ios, mac

# --- the iPhone app ---------------------------------------------------------


def test_the_room_mode_model_pins_are_the_cores_pins() -> None:
    found = {
        name: (sha, int(size))
        for name, sha, size in re.findall(
            r'"([a-z0-9_.]+\.onnx)": \("([0-9a-f]{64})", (\d+)\)', read("domovoi/satellite_media/fetchers.py")
        )
    }
    assert found == ios("RoomModels.pins")


def test_the_track_credits_are_the_webs_words() -> None:
    jsx = read("web/static/components.jsx")
    assert f"`{ios('MusicCredits.lead')}${{extra.join('{ios('MusicCredits.joiner')}')}}`" in jsx
    assert "!shown.includes(n.trim().toLowerCase())" in jsx


def test_the_read_only_playlist_words_are_the_servers_and_the_webs() -> None:
    source = read("domovoi/library_playlists_import.py")
    message = source.split("READ_ONLY_MESSAGE = (", 1)[1].split(")", 1)[0]
    assert "".join(message.split('"')[1::2]) == ios("MusicPlaylistReadOnly.readOnlyText")
    jsx = read("web/static/music.jsx")
    assert f"'{ios('MusicPlaylistReadOnly.eyebrowWord')}'" in jsx
    assert f">{ios('MusicPlaylistReadOnly.copyButton')}<" in jsx
    assert ios("MusicPlaylistReadOnly.note") in " ".join(jsx.split())
    assert "fire(`copied to “${p.name}”`)" in jsx


# The phone's Tor library: git holds only its SHA256SUMS, BUILD-INFO.txt and
# Package.swift. The files inside the downloaded zip are the Swift tests'.

TOR = "ios/Vendor/domovoi-tor"
TOR_FILES = tuple(
    ["DomovoiTor.xcframework/Info.plist"]
    + [
        f"DomovoiTor.xcframework/{slice_}/{name}"
        for slice_ in ("ios-arm64", "ios-arm64_x86_64-simulator")
        for name in ("Headers/domovoi_tor.h", "Headers/domovoi_tor_pq.h", "Headers/module.modulemap",
                     "libdomovoi_tor.a")
    ]
)


def _tor_sums() -> dict[str, str]:
    out = {}
    for line in read(f"{TOR}/SHA256SUMS").split("\n"):
        if line:
            parts = line.split("  ")
            assert len(parts) == 2, line
            out[parts[1]] = parts[0]
    return out


def test_sha256sums_records_every_tor_file_and_the_zip() -> None:
    sums = _tor_sums()
    assert set(sums) == {*TOR_FILES, "DomovoiTor.xcframework.zip"}
    for path, digest in sums.items():
        assert re.fullmatch(r"[0-9a-f]{64}", digest), path


def test_the_tor_package_fetches_the_recorded_zip_from_this_artis_release() -> None:
    """The release is named for the Arti that built it (BUILD-INFO.txt, the
    crate's Cargo.lock), with an optional suffix for a rebuild: the same rule
    as release-assets.sh and the SBOM."""
    manifest = read(f"{TOR}/Package.swift")
    zip_sum = _tor_sums()["DomovoiTor.xcframework.zip"]
    assert f'let checksum = "{zip_sum}"' in manifest, "Package.swift's checksum is not SHA256SUMS' zip"
    info = read(f"{TOR}/BUILD-INFO.txt").split("\n")
    arti = next(line.removeprefix("arti-client: ") for line in info if line.startswith("arti-client: "))
    assert f'name = "arti-client"\nversion = "{arti}"' in read("native/domovoi-tor/Cargo.lock"), (
        "BUILD-INFO.txt's Arti is not Cargo.lock's"
    )
    prefix = 'let release = "https://github.com/coders-farm-official/domovoi-models/releases/download/domovoi-tor-arti-'
    lines = [line for line in manifest.split("\n") if line.startswith(prefix)]
    assert lines, "Package.swift has no release line"
    assert lines[0].endswith('"'), lines[0]
    tag = lines[0][len(prefix) : -1]
    assert re.fullmatch(rf"{re.escape(arti)}(-[a-z0-9]+)?", tag), f"release tag {tag} is not for Arti {arti}"


# --- the Mac server ---------------------------------------------------------


def test_the_menu_bar_paths_are_the_dashboard_mascots() -> None:
    svg = read("web/static/assets/domovoi.svg")
    assert re.findall(r' d="([^"]+)"', svg) == mac("Mascot.paths")
    circles = re.findall(r'<circle cx="([0-9.]+)" cy="([0-9.]+)" r="([0-9.]+)"', svg)
    assert [tuple(float(v) for v in c) for c in circles] == [tuple(map(float, e)) for e in mac("Mascot.eyes")]
    assert 'stroke-width="1.4"' in svg


def test_the_release_asset_names_are_finish_releases() -> None:
    finish = read("scripts/release/finish_release.py")
    for key, name in (
        ("MAC_SETUP_ASSET", "package"),
        ("MAC_SETUP_SIG_ASSET", "packageSig"),
        ("MAC_MANIFEST_ASSET", "manifest"),
        ("MAC_MANIFEST_SIG_ASSET", "manifestSig"),
        ("MAC_SETUP_NAMESPACE", "packageNamespace"),
        ("MAC_MANIFEST_NAMESPACE", "manifestNamespace"),
        ("MAC_MANIFEST_KIND", "manifestKind"),
    ):
        value = mac(f"MacReleaseNames.{name}")
        assert f'{key} = "{value}"' in finish, f"{key} is {value} in finish_release.py"


def test_the_mac_package_ships_the_key_the_updates_trust() -> None:
    build = read("mac/build.sh")
    assert 'cp "$RELEASE_KEY" "$S/installer/release-signing.pub"' in build, "share/installer/release-signing.pub"
    assert "PROJECT_KEY=$REPO/windows/installer/release-signing.pub" in build, "the project's key by default"
    assert "needs --release-repo (a throwaway fork)" in build, (
        "a throwaway key never points at the project's releases"
    )
    assert mac("MacReleaseNames.keyFile") == "installer/release-signing.pub"


def test_the_mac_host_file_paths_are_the_cores_own() -> None:
    assert f'HOST_LAN_FILE = "{mac("HostFiles.lanFile")}"' in read("domovoi/lan_address.py")
    assert f'HOST_SIDE_FILE = "{mac("HostFiles.sideFile")}"' in read("domovoi/windows_side.py")


def test_the_core_reads_the_keys_the_mac_side_file_writes() -> None:
    side = read("domovoi/windows_side.py")
    assert "updates == 1" in side, "the core reads the number 1"
    assert 'doc.get("build_commit")' in side, "the key the core reads"
    host_kind = read("domovoi/host_kind.py")
    assert 'doc.get("card_helper")' in host_kind and "v == 1" in host_kind, "the key and the number the core reads"


def test_windows_mounts_the_offline_kit_where_the_mac_does() -> None:
    assert f'MountPoint = "{mac("KitNames.guestMount")}"' in read("windows/common/OfflineKit.cs")


def test_provision_sh_takes_the_macs_kit() -> None:
    """With ``--ollama-url`` too: a Mac's VM is not refused."""
    provision = read("scripts/linux/provision.sh")
    assert "--offline-kit) OFFLINE_KIT=$val ;;" in provision
    assert "is not supported yet: the offline kit installs on a PC" not in provision
    assert "the Mac's setup copies the kit's models into its Ollama before this runs" in provision


def test_the_mac_app_asks_for_an_administrator_only_through_setup_commands() -> None:
    """Every ``runAsAdmin`` in the app passes a SetupCommands argv: a button
    that built its own would escape the Swift tests of those commands."""
    src = read("mac/Sources/Domovoi/SetupModel.swift")
    calls = src.split("try runAsAdmin(")[1:]
    assert len(calls) == 3, "install/repair, setup code, uninstall"
    for call in calls:
        assert call.startswith(("helper, args", "helper, SetupCommands.", "uninstaller, args")), call[:120]
    assert "let args = SetupCommands.install(" in src
    assert "let args = SetupCommands.uninstall(" in src
    # The menu-bar icon: every administrator call is the helper with a
    # SetupCommands argv, and nothing else in it asks for an administrator.
    menu = read("mac/Sources/Domovoi/MenuBar.swift")
    menu_calls = menu.split("try runAsAdmin(")[1:]
    assert len(menu_calls) == 4, "restart, keep awake, start after a power failure, save logs"
    for call in menu_calls:
        assert call.startswith("helper, SetupCommands."), call[:80]
    assert menu.count("administrator privileges") == 0, "only AdminScript builds the prompt"
    # The card helper's window asks for no administrator at all (owner,
    # 2026-11-03): a standard account prepares a card by itself.
    card = read("mac/Sources/Domovoi/CardWindow.swift")
    for word in ("runAsAdmin(", "osascript", "AdminScript", "administrator privileges", "menu.helper"):
        assert word not in card, f"CardWindow.swift: {word}"
    # And the helper has no card command left to call.
    assert "card-write" not in read("mac/Sources/DomovoiHelper/main.swift")
    main = read("mac/Sources/Domovoi/AppMain.swift")
    assert "runAsAdmin" not in main and "osascript" not in main


def test_the_mac_menu_says_a_restarts_result_through_the_route() -> None:
    menu = read("mac/Sources/Domovoi/MenuBar.swift")
    assert "self.notify(RestartResult.backPrefix" not in menu, "a back result never goes only to a notification"
    assert menu.count("self.sayResult(RestartResult.backPrefix") == 2, "both restart paths"
    assert "ResultRoute.decide(" in menu


def test_the_mac_app_sends_its_own_account() -> None:
    src = read("mac/Sources/Domovoi/SetupModel.swift")
    assert "SetupCommands.uninstall(removeEverything: removeEverything, forUID: getuid())" in src
    menu = read("mac/Sources/Domovoi/MenuBar.swift")
    assert ("MenuBarQuit.shouldQuit(setupWindowOpen: app?.setupWindow != nil, "
            "setupBusy: app?.setupModel.busy == true") in menu
    assert "static func uninstalled(" not in menu, "the one quit rule is MenuBarQuit's"


def test_the_mac_package_files_hang_together() -> None:
    dist = read("mac/installer/distribution.xml")
    assert 'hostArchitectures="arm64"' in dist
    assert "DomovoiCore.pkg" in dist
    assert f'<pkg-ref id="{mac("Layout.packageID")}"' in dist
    info = read("mac/installer/Info.plist").replace("@VERSION@", "0.2.0-dev").replace("@PKG_VERSION@", "0.2.0")
    plist = plistlib.loads(info.encode("utf-8"))
    assert plist["CFBundleExecutable"] == "Domovoi", "the app target's name"
    assert plist["LSMinimumSystemVersion"] == "26.0"
    # One install script, which never opens the app while Installer runs
    # (P3-1): it starts the job that opens Setup after Installer has quit.
    assert os.listdir(REPO / "mac/installer/scripts") == ["postinstall"]
    post = read("mac/installer/scripts/postinstall")
    commands = [line.strip() for line in post.split("\n") if line and not line.strip().startswith("#")]
    assert not [c for c in commands if c.startswith("open ") or "/usr/bin/open" in c], "postinstall opens nothing"
    assert 'bootstrap "gui/$uid"' in post, "the job goes to the console user's GUI session"
    assert "COMMAND_LINE_INSTALL" in post
    assert post.endswith('main "$@"\nexit 0\n'), "it always exits 0"
    for script in ("mac/installer/scripts/postinstall", "mac/installer/open-setup.sh"):
        assert os.access(REPO / script, os.X_OK), script
    assert 'require-scripts="false"' in dist
    # Train 1 finding 1: the page says Setup opens on Close, with Applications
    # as the fallback.
    conclusion = read("mac/installer/resources/conclusion.html")
    assert "Domovoi Setup opens when you close this window" in conclusion
    assert "open <b>Domovoi</b> from your Applications" in conclusion
    build = read("mac/build.sh")
    assert "BundleIsRelocatable false" in build, "the app never lands in a build folder"
    assert "--identifier com.domovoi.mac " in build
    assert '--scripts "$W/scripts"' in build
    assert '"$MAC/installer/open-setup.sh" "$S/installer/"' in build, "the waiter ships in share/installer"
    assert "Scripts/postinstall" in build, "build.sh checks the script landed in the package"
    assert "work.noindex" in build, "the staged app never lands where Spotlight indexes"
