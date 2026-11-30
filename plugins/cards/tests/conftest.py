import sys
from pathlib import Path

import pytest

from domovoi.sdk.testing import make_stub_sdk

# Make domovoi_plugin_cards importable when tests run from this dir.
sys.path.insert(0, str(Path(__file__).parents[1]))


@pytest.fixture
def stub_sdk():
    """A fully stubbed PluginSDK (design §13.1): in-memory event bus,
    recording playback/acquisition/sessions doubles, togglable
    connectivity — handler and worker tick() tests need no DB, no core."""
    return make_stub_sdk("cards")
