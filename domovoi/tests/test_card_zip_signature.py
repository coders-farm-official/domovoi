"""The satellite card zip is signed by the house, and the Windows card helper
refuses one that isn't (WIN-6).

``windows/tests/card-signature.json`` is a signed zip's files as the server
writes them, from a fixed key; the C# tests (windows/tests/TrayTests.cs)
check it with the helper's own verifier, so the two sides can't drift.
Regenerate it with ``python -m domovoi.tests.test_card_zip_signature``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import tempfile
from pathlib import Path

from domovoi import server_identity
from domovoi.satellite_media import overlay

REPO_ROOT = Path(__file__).resolve().parents[2]
VECTOR = REPO_ROOT / "windows" / "tests" / "card-signature.json"
GOLDENS = REPO_ROOT / "windows" / "tests" / "card-goldens.json"

_SEED = hashlib.sha256(b"domovoi card zip test key").digest()


def _identity() -> server_identity.ServerIdentity:
    return server_identity.ServerIdentity(seed=_SEED, public=server_identity.public_key_for(_SEED))


def _files() -> dict[str, bytes]:
    zips = json.loads(GOLDENS.read_text(encoding="utf-8"))["zips"]["portal"]
    payload = b"a payload, not really a tar"
    identity = _identity()
    return {
        "README.txt": b"Domovoi satellite overlay\n",
        "config.txt": base64.b64decode(zips["config"]),
        "cmdline.txt": base64.b64decode(zips["cmdline"]),
        "userconf.txt": b"domovoi:$6$salt$hash\n",
        "domovoi/firstrun.sh": b"#!/bin/sh\necho stage 1\n",
        "domovoi/payload.tar.gz": payload,
        "domovoi/payload.sha256": f"{hashlib.sha256(payload).hexdigest()}  payload.tar.gz\n".encode(),
        "domovoi/build-info.json": json.dumps({
            "schema": 1, "board": "pi02w", "mic_profile": "respeaker_2mic_hat_v2",
            "built_at": "2026-10-16T21:04:11-0400", "offline": True}).encode(),
        "domovoi/device-info.json": json.dumps({
            "domovoi_setup": 1, "setup_transport": "portal",
            "ap_ssid": "Domovoi-Setup-3FA9"}).encode(),
        "domovoi/server-identity.json": json.dumps(identity.public_document()).encode(),
    }


def _build_vector(staging: Path) -> dict:
    files = _files()
    for name, body in files.items():
        dest = staging / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
    identity = _identity()
    overlay.sign_card_zip(staging, identity)
    for name in (overlay.CARD_MANIFEST_PATH, overlay.CARD_SIGNATURE_PATH):
        files[name] = (staging / name).read_bytes()
    return {
        **identity.public_document(),
        "files": {n: base64.b64encode(b).decode("ascii") for n, b in sorted(files.items())},
    }


def test_the_windows_tests_vector_is_what_the_server_signs(tmp_path):
    assert json.loads(VECTOR.read_text(encoding="utf-8")) == _build_vector(tmp_path)


def test_the_signature_covers_every_file_but_the_readme(tmp_path):
    vector = _build_vector(tmp_path)
    files = {n: base64.b64decode(b) for n, b in vector["files"].items()}
    body = files[overlay.CARD_MANIFEST_PATH]
    listed = json.loads(body)["files"]
    assert set(listed) == set(files) - set(overlay.UNSIGNED_ZIP_FILES)
    assert all(hashlib.sha256(files[n]).hexdigest() == h for n, h in listed.items())
    signature = base64.b64decode(files[overlay.CARD_SIGNATURE_PATH].strip())
    public = base64.b64decode(vector["public_key"])
    assert server_identity.verify(public, server_identity.card_zip_message(body), signature)
    assert not server_identity.verify(public, server_identity.card_zip_message(body + b" "), signature)


def test_the_card_helper_signs_over_the_same_context():
    src = (REPO_ROOT / "windows" / "tray" / "CardZip.cs").read_text(encoding="ascii")
    context = server_identity.CARD_ZIP_CONTEXT.decode("ascii")
    assert f'SignContext = "{context}\\n"' in src
    assert overlay.CARD_MANIFEST_PATH in src and overlay.CARD_SIGNATURE_PATH in src


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        VECTOR.write_text(json.dumps(_build_vector(Path(tmp)), indent=2) + "\n",
                          encoding="utf-8", newline="\n")
