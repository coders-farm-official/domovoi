"""The dev disk load tools (2026-12-03, design-notes DEV-DISK-LOAD.md):
scripts/dev/affected_tests.py and scripts/dev/test-db.{sh,ps1}."""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _affected():
    spec = importlib.util.spec_from_file_location("affected_tests", REPO / "scripts" / "dev" / "affected_tests.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_change_maps_to_the_tests_that_name_it() -> None:
    at = _affected()
    tests, unmatched = at.affected([
        "domovoi/tests/test_machine_slot.py",            # a test: itself
        "web/backend/api/claim_requests.py",              # named by path / module
        "domovoi/db/migrations/V094__search_credits_qualified.sql",
    ])
    assert "domovoi/tests/test_machine_slot.py" in tests
    assert "domovoi/tests/test_claim_approval.py" in tests
    assert "domovoi/tests/test_db_dump_restores.py" in tests
    assert unmatched == []


def test_the_shared_test_setup_is_left_to_ci() -> None:
    at = _affected()
    tests, unmatched = at.affected(["domovoi/tests/conftest.py"])
    assert tests == [] and unmatched == []


def test_keys_cover_path_module_and_import_forms() -> None:
    at = _affected()
    keys = at.keys_for("domovoi/tests/machine_slot.py")
    assert "domovoi.tests.machine_slot" in keys and "from domovoi.tests import machine_slot" in keys
    assert "__init__.py" not in at.keys_for("domovoi/handlers/__init__.py")


def test_the_ram_database_is_throwaway_and_never_on_a_house_port() -> None:
    for name in ("test-db.sh", "test-db.ps1"):
        src = (REPO / "scripts" / "dev" / name).read_text(encoding="utf-8")
        for flag in ("fsync=off", "synchronous_commit=off", "full_page_writes=off",
                     "wal_level=minimal", "max_wal_senders=0", "--tmpfs", "--memory"):
            assert flag in src, (name, flag)
        for port in ("6369", "6370", "6432", "11434"):
            assert port in src, (name, port)        # refused by name
        assert "6436" in src and "migrate" in src
        # The same images as the compose file and CI, by digest.
        assert "postgres:16.15-trixie@sha256:" in src and "flyway/flyway:10.22.0@sha256:" in src
