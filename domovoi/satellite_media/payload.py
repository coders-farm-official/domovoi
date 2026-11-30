"""Assemble the offline satellite payload (payload.tar.gz).

Everything Domovoi-specific comes from the LOCAL machine: the satellite
source tree (same allowlist as the /v1/satellite-code channel), enabled
plugins' [satellite] payloads, rendered sounds + trained wake models, the
wheel/deb/model caches, systemd units, and the bootstrap scripts. The
result is a tar.gz + sha256 that stage 1 verifies and unpacks fully
offline.

Layout (see the plan's §1.2):

    payload/
      manifest.json          {schema, files: {rel: sha256}}
      satellite/ …           code snapshot
      pyproject.toml
      wheels/ debs/ dtbo/ oww_models/ sounds/ wake_models/
      plugins/<slug>/ …      + <slug>/.meta.json
      system/  …             units + sudoers + apply-payload
      bootstrap/stage2.sh
"""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import shutil
import tarfile
from pathlib import Path
from typing import Any, Callable

from domovoi.config import settings
from domovoi.satellite_media import cache, fetchers, overlay
from domovoi.satellite_payload import enabled_satellite_plugins, payload_files

log = logging.getLogger(__name__)

# Keep in sync with domovoi/main.py::_SAT_CODE_EXT_ALLOW (duplicated here
# so assembling a payload never imports the core app module).
# ".example" earns its place: satellite/config.toml.example is the
# TEMPLATE apply_provision builds every device config from. Without it the
# very first step of provisioning raises FileNotFoundError, before the
# radio is touched — so the device looks like it failed to join Wi-Fi.
_CODE_EXT_ALLOW = frozenset(
    {".py", ".toml", ".txt", ".md", ".service", ".sh", ".ps1", ".json", ".example"}
)


def embedded_text(source: Path, name: str) -> str:
    """A string constant assigned at the top level of ``source``, read with
    ``ast`` rather than by importing it: the core never imports the
    satellite package. Raises RuntimeError when it is not there."""
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in node.targets
        ):
            value = ast.literal_eval(node.value)
            if isinstance(value, str):
                return value
    raise RuntimeError(f"{name} is not a string constant in {source}")


def _allowed_code_file(p: Path) -> bool:
    if p.suffix not in _CODE_EXT_ALLOW:
        return False
    if "__pycache__" in p.parts or "tests" in p.parts:
        return False
    name = p.name
    if not name or name.endswith((".bak", ".pyc")) or name.startswith(".env"):
        return False
    return True


def _copy_tree(src: Path, dest: Path, keep: Callable[[Path], bool]) -> int:
    n = 0
    for f in sorted(src.rglob("*")):
        if f.is_symlink() or not f.is_file() or not keep(f):
            continue
        rel = f.relative_to(src)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, target)
        n += 1
    return n


def _pinned_wheel(repo_root: Path, python_version: str) -> Callable[[Path], bool]:
    """Whether a wheel file's SHA-256 is one this release's Pi locks allow
    for its package."""
    from domovoi.satellite_linux import normalize

    allowed = fetchers.pi_wheel_hashes(repo_root, python_version)

    def ok(p: Path) -> bool:
        return p.suffix == ".whl" and fetchers._sha256_file(p) in allowed.get(
            normalize(p.name.split("-", 1)[0]), set())

    return ok


def _pinned_oww(p: Path) -> bool:
    pin = fetchers.OWW_MODEL_FILES.get(p.name)
    return pin is not None and p.stat().st_size == pin[1] and fetchers._sha256_file(p) == pin[0]


async def assemble(
    workspace: Path,
    *,
    repo_root: Path,
    python_version: str,
    os_release: str,
    progress: Callable[[str], None] = lambda msg: None,
) -> dict[str, Any]:
    """Build ``payload/`` under ``workspace``, then tar it. Returns
    ``{"tar": Path, "sha256": str, "bytes": int, "plugins": [...],
    "warnings": [...]}``."""
    pay = workspace / "payload"
    if pay.exists():
        shutil.rmtree(pay)
    pay.mkdir(parents=True)
    warnings: list[str] = []

    progress("collecting the room software")
    n = _copy_tree(repo_root / "satellite", pay / "satellite", _allowed_code_file)
    if n == 0:
        raise RuntimeError(f"no satellite code found under {repo_root}")
    if (repo_root / "pyproject.toml").is_file():
        shutil.copy2(repo_root / "pyproject.toml", pay / "pyproject.toml")

    progress("collecting caches")
    # What runs as root or as the wake word on every card is held to its pin
    # again here, as it is copied (review round 7, R7-SAT-1): the cache can
    # have been filled by an offline kit or by hand, and a check made when it
    # was filled is not one made now. Wheels: a hash this release's locks
    # allow for that package (fetchers.pi_wheel_locks); the wake-word models:
    # OWW_MODEL_FILES; the XVF3800 tool: XVF_HOST_SHA256, both files or
    # neither. Anything else in those buckets is left off the card, said in
    # a warning. (debs come from this server's own fetch, checked by apt
    # against Debian's key; dtbo is placed by hand. Neither has a pin.)
    wheel_ok = _pinned_wheel(repo_root, python_version)
    for bucket_name, sub in (
        ("wheels", python_version),
        ("debs", os_release),
        ("dtbo", None),
        ("oww_models", None),
        ("xvf_host", None),
    ):
        src = cache.CACHE_ROOT / bucket_name / (sub or "")
        src = Path(str(src).rstrip("/\\"))
        if not (src.is_dir() and any(src.iterdir())):
            warnings.append(f"cache bucket {bucket_name!r} is empty")
            continue
        if bucket_name == "xvf_host":
            problem = fetchers.verify_xvf_host_tree(src)
            if problem:
                warnings.append(f"the XVF3800 LED tool in the cache is not the pinned one ({problem}): it was "
                                "left off this card, so its ring stays dark until the tool is fetched again")
                continue
            _copy_tree(src, pay / bucket_name,
                       lambda p, top=src: p.parent == top and p.name in fetchers.XVF_HOST_SHA256)
            continue
        keep = {"wheels": wheel_ok, "oww_models": _pinned_oww}.get(bucket_name, lambda p: True)
        left: list[str] = []

        def judged(p: Path, keep=keep, left=left) -> bool:
            ok = keep(p)
            if not ok:
                left.append(p.name)
            return ok

        _copy_tree(src, pay / bucket_name, judged)
        if left:
            warnings.append(f"{len(left)} file(s) in the {bucket_name} cache match no pin in this release and were "
                            f"left off this card: {', '.join(sorted(left)[:5])}")

    progress("collecting sounds + wake models")
    sounds_dir = Path(getattr(settings, "sounds_dir", "")) if getattr(settings, "sounds_dir", "") else None
    if sounds_dir and sounds_dir.is_dir():
        _copy_tree(sounds_dir, pay / "sounds", lambda p: True)
    # Warn on the FILES, not on an exception. Rendering happens in the core
    # (the web process may not import domovoi.clients.tts - design §5.1), so
    # what matters here is simply whether the clips arrived. Checking the
    # artifact rather than the attempt is also what catches a render that
    # silently produced nothing.
    if not list((pay / "sounds" / "setup").glob("*.wav")):
        warnings.append(
            "no setup clips in the payload - this room device will set itself "
            "up silently (the ring still works)"
        )

    wm = Path(settings.wake_models_dir) if getattr(settings, "wake_models_dir", "") else None
    if wm and wm.is_dir():
        _copy_tree(wm, pay / "wake_models", lambda p: True)

    progress("collecting plugin payloads")
    plugins_meta: list[dict[str, str]] = []
    for entry in await enabled_satellite_plugins():
        slug, decl = entry["slug"], entry["decl"]
        files = payload_files(entry["root"], decl)
        pdir = pay / "plugins" / slug
        for rel, src_path in files.items():
            target = pdir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_path, target)
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / ".meta.json").write_text(
            json.dumps({
                "version": entry["version"],
                "apt_packages": decl["apt_packages"],
                "pip_requirements": decl["pip_requirements"],
                "post_install": decl["post_install"],
            }, indent=2),
            encoding="utf-8",
        )
        plugins_meta.append({"slug": slug, "version": entry["version"]})

    progress("collecting system files")
    system = pay / "system"
    system.mkdir()
    sat_dir = repo_root / "satellite"
    shutil.copy2(sat_dir / "domovoi-satellite.service", system / "domovoi-satellite.service")
    shutil.copy2(
        sat_dir / "scripts" / "domovoi-provisioning.service",
        system / "domovoi-provisioning.service",
    )
    # The host name domovoi-<room>, set before NetworkManager starts, so
    # the router learns it from the first DHCP request of every boot: the
    # unit and the root-owned, self-contained helper it runs, both from
    # the text satellite/net_settings.py carries (the boot step writes the
    # same text on a card prepared before this). Stage 1 installs them
    # root's; neither ever runs the satellite account's code.
    for name, const in (("domovoi-hostname.service", "EARLY_UNIT_TEXT"),
                        ("domovoi-set-hostname", "EARLY_HELPER_TEXT")):
        (system / name).write_text(
            embedded_text(sat_dir / "net_settings.py", const), encoding="utf-8", newline="\n"
        )
    shutil.copy2(
        overlay.TEMPLATES_DIR / "domovoi-bootstrap.service",
        system / "domovoi-bootstrap.service",
    )
    # The Wi-Fi guard (satellite/wifi_guard.py): keeps wpa_supplicant to the
    # AKMs the radio can do (no FT, no SAE on a Pi Zero 2 W). Self-contained
    # and stdlib-only, so stage 1 installs it root-owned and the system
    # Python runs it in isolated mode, never from the satellite account's
    # code tree.
    shutil.copy2(sat_dir / "wifi_guard.py", system / "domovoi-wifi-guard")
    shutil.copy2(
        sat_dir / "scripts" / "domovoi-wifi-guard.service",
        system / "domovoi-wifi-guard.service",
    )
    shutil.copy2(
        sat_dir / "scripts" / "domovoi-apply-payload",
        system / "domovoi-apply-payload",
    )
    # The root helper that takes the clock and time zone from the server.
    # Extensionless like apply-payload, so the code-snapshot allowlist above
    # never carries it: it is installed by stage 1 as root's, on purpose.
    shutil.copy2(
        sat_dir / "scripts" / "domovoi-sync-time",
        system / "domovoi-sync-time",
    )
    # The reboot helper the client's self-check calls after 15 minutes with
    # no server and a silent gateway. Extensionless and root-installed like
    # the two above; the sudoers line allows it with no arguments.
    shutil.copy2(
        sat_dir / "scripts" / "domovoi-reboot",
        system / "domovoi-reboot",
    )
    # The radio-reset helper: the self-check's next rung when `nmcli
    # connection up id domovoi-home` timed out on a link that is down.
    # Root-installed and argv-less like the reboot helper.
    shutil.copy2(
        sat_dir / "scripts" / "domovoi-wifi-reset",
        system / "domovoi-wifi-reset",
    )
    # The security-check helper: when the house network will not come back,
    # it looks at the router and makes the house profile's security match
    # (satellite/wifi_adapt.py). Root-installed and argv-less like the two
    # above.
    shutil.copy2(
        sat_dir / "scripts" / "domovoi-wifi-adapt",
        system / "domovoi-wifi-adapt",
    )
    # The XVF3800 wrapper (satellite/xvf_guard.py): the one way the account
    # reaches xvf_host as root, and only for the operations it needs. Stage 1
    # installs it root's as /usr/local/sbin/domovoi-xvf; sudoers names it.
    shutil.copy2(sat_dir / "xvf_guard.py", system / "domovoi-xvf")
    # The verifier that helper uses to make the server prove who it is.
    # Shipped separately from the copy under satellite/ because first boot
    # installs THIS one root-owned: the helper runs as root on the
    # satellite user's request and must not execute that user's files.
    shutil.copy2(sat_dir / "_ed25519.py", system / "domovoi_ed25519.py")
    (system / "sudoers").write_text(
        overlay.render_template("sudoers.tmpl", {}), encoding="utf-8", newline="\n"
    )
    # domovoi-status is rendered by the BUILDER and dropped in by finalize():
    # it needs the mic profile, to know which ALSA card the setup clips have
    # to play through.

    # manifest.json over everything assembled so far (+ bootstrap below).
    progress("hashing payload")
    boot = pay / "bootstrap"
    boot.mkdir()
    # stage2 is rendered per-build by the builder (needs the user); a
    # placeholder keeps the layout stable if the builder skips rendering.
    manifest: dict[str, str] = {}
    for f in sorted(pay.rglob("*")):
        if f.is_file():
            manifest[f.relative_to(pay).as_posix()] = hashlib.sha256(
                f.read_bytes()
            ).hexdigest()
    (pay / "manifest.json").write_text(
        json.dumps({"schema": 1, "files": manifest}, indent=2), encoding="utf-8"
    )

    return {"dir": pay, "plugins": plugins_meta, "warnings": warnings}


def finalize(
    workspace: Path, pay: Path, stage2: str, status_helper: str = ""
) -> dict[str, Any]:
    """Drop the rendered scripts in, tar the payload, and hash it."""
    (pay / "bootstrap" / "stage2.sh").write_text(
        stage2, encoding="utf-8", newline="\n"
    )
    if status_helper:
        (pay / "system" / "domovoi-status").write_text(
            status_helper, encoding="utf-8", newline="\n"
        )
    tar_path = workspace / "payload.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        tf.add(pay, arcname="payload")
    digest = hashlib.sha256(tar_path.read_bytes()).hexdigest()
    return {"tar": tar_path, "sha256": digest, "bytes": tar_path.stat().st_size}
