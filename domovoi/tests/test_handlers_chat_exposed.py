"""/v1/handlers says which handlers chat mode offers as tools (LC-13, F-P014).

Testing's plugin board read the tool schemas of sleep, romm, weather and
radio from /v1/handlers with no way to tell whether chat mode would offer
them. Chat exposure is Handler.chat_exposed; for a plugin it is its
manifest's [[handlers]] chat_exposed, which the loader cross-checks
against the code (plugins_runtime/contracts.py refuses a mismatch). The
registry now reports it.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from domovoi import main
from domovoi.handlers.base import HandlerDisplay
from domovoi.models import HandlerInfo


def _listed() -> dict[str, HandlerInfo]:
    return {h.name: h for h in asyncio.run(main.handlers())}


def test_core_handlers_report_their_chat_exposure() -> None:
    listed = _listed()
    assert listed["music"].chat_exposed is True          # an organic media tool (#8)
    assert listed["timer"].chat_exposed is False
    assert HandlerInfo.model_fields["chat_exposed"].default is False


def test_a_plugin_handler_reports_what_its_manifest_says(monkeypatch) -> None:
    def plugin(name: str, exposed: bool):
        return SimpleNamespace(
            name=name, requires_network="no", tool_schema={"name": name}, fast_paths=[],
            priority_band=300, plugin_slug=name, display=HandlerDisplay(label=name),
            example_phrases=(), chat_exposed=exposed,
        )

    monkeypatch.setattr(main, "HANDLERS", [plugin("sleep", False), plugin("weather", True)])
    listed = _listed()
    assert listed["sleep"].chat_exposed is False and listed["sleep"].origin == "sleep"
    assert listed["weather"].chat_exposed is True


def test_the_loader_holds_code_to_the_manifest() -> None:
    """Why the registry's value is the manifest's: a plugin whose code and
    manifest disagree is refused at load."""
    from pathlib import Path

    src = (Path(main.__file__).parent / "plugins_runtime" / "contracts.py").read_text(encoding="utf-8")
    assert 'bool(getattr(h, "chat_exposed", False)) != decl.chat_exposed' in src
