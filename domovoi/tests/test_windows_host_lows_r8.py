"""Round 8 lows in the Windows host sources and their docs.

* R8-HOSTS-3: the host writes memory.json for the tray with the Users read
  rule (the tray runs as the signed-in person), like the other tray files.
* R8-HOSTS-1: the host is not an administrator, so the fast-transfer
  firewall rule is removed at the next update or Setup run, and the
  security document says so rather than "only while on".
* R8-DOCKER-3: the guard document says an unlabelled container under the
  player or decoder prefix is listed, not judged.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_memory_json_is_written_for_users() -> None:
    src = _read("windows/host/Host.cs")
    body = src[src.index("void ReportMemory("):]
    line = next(x for x in body.splitlines() if "MemoryShare.TrayFile" in x)
    assert "MediaPrep.WriteForUsers(" in line
    assert "AtomicFile.WriteAllText" not in line


def test_fast_transfer_rule_doc_matches_what_the_host_can_do() -> None:
    text = _read("docs/SECURITY_PRIVACY.md")
    flat = re.sub(r"\s+", " ", text)
    assert "only while fast transfer is on" not in flat
    assert "next update or Setup run" in flat
    assert "Remove-NetFirewallHyperVRule -Name Domovoi-FastTransfer-6372" in flat


def test_guard_doc_states_unlabelled_prefix_containers_are_not_judged() -> None:
    flat = re.sub(r"\s+", " ", _read("docs/SECURITY_PRIVACY.md"))
    assert "unlabelled container under those prefixes is listed as unrecognized" in flat
    flat = re.sub(r"\s+", " ", _read("docs/CONTAINER_GUARD.md"))
    assert "unlabelled container under the player or decoder prefix" in flat
