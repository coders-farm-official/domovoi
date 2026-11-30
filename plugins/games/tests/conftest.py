"""Games hub test harness.

Importing ``domovoi.tests.conftest`` FIRST pins ``USE_STUBS=true`` and
derives the ``*_test`` DATABASE_URL (refusing to run otherwise) before any
other domovoi import, the same guard discipline as the core suite and
plugins/radio. Core's ``db_session`` and its isolation fixtures are
re-exported here, so the Friend Houses tests (test_fh_core.py,
test_loopback.py) run under core's own pytest with no extra flags.
"""

import sys
from pathlib import Path

# Env pinning + the _test-suffix refusal guard run at import time.
from domovoi.tests.conftest import (  # noqa: F401  (re-exported fixtures)
    _internet_answer_unset,
    _isolate_admin_config_dir,
    _isolate_command_captures,
    _isolate_update_state,
    _no_house_names,
    _not_shutting_down,
    db_session,
    requires_db,
)

import pytest

from domovoi.sdk.testing import make_stub_sdk

# Make domovoi_plugin_games importable when tests run from this dir, and
# the test helpers (test_online, sketch_game) importable by name.
sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))


@pytest.fixture
def stub_sdk():
    """A fully stubbed PluginSDK (design §13.1): in-memory event bus,
    recording playback/acquisition/sessions doubles, togglable
    connectivity — handler and worker tick() tests need no DB, no core."""
    return make_stub_sdk("games")
