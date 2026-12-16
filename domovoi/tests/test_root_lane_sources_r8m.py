"""Round 8 final review, ROOT lane: what root runs and what it trusts, asserted
from the sources (the bash behaviour itself is tested on Linux CI:
scripts/linux/tests)."""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _text(path: str) -> str:
    return (REPO / path).read_text(encoding="utf-8")


def test_root_checks_commit_signatures_with_ssh_only_r8m_root_4() -> None:
    for path in ("scripts/linux/update-verifier.sh", "scripts/linux/apply-update.sh",
                 "scripts/linux/install-update-unit.sh", "scripts/linux/provision.sh"):
        text = _text(path)
        assert "gpg.program=false" in text, path
        assert "gpg.openpgp.program=false" in text, path
        assert "gpg.x509.program=false" in text, path
        assert "gpg.program=gpg" not in text and "gpg.x509.program=gpgsm" not in text, path
        assert "gpg.ssh.program=ssh-keygen" in text, path


def test_uninstall_and_os_jobs_are_run_from_the_verified_copy_r8m_root_3() -> None:
    doc = _text("docs/LINUX_HOST.md")
    assert "sudo bash /opt/domovoi/scripts/linux/os-jobs.sh" not in doc
    assert 'sudo bash "$COPY/scripts/linux/uninstall.sh"' in doc
    assert 'sudo bash "$COPY/scripts/linux/os-jobs.sh"' in doc
    script = _text("scripts/linux/uninstall.sh")
    assert "sudo bash $CHECKOUT/scripts/linux/uninstall.sh" not in script
    assert 'uninstall.sh\\" --remove-everything' in script
    # the verified copy carries both scripts: the verifier exports scripts/linux whole, tests aside
    verifier = _text("scripts/linux/update-verifier.sh")
    assert "VX_PATHS=(scripts/linux " in verifier and "VX_SKIP=scripts/linux/tests/" in verifier
