"""Who opts out of the wake-phrase filter. It is on by default; an opt-out is
for fixed words of the house's own, and a new one is added here on purpose."""

from __future__ import annotations

import ast
from pathlib import Path

from domovoi.handlers import HANDLERS

PACKAGE = Path(__file__).resolve().parent.parent


def test_which_handlers_opt_out() -> None:
    assert sorted(h.name for h in HANDLERS if h.own_words) == [
        "guest_wifi", "help", "help_desk", "house_facts", "wifi"]
    assert sorted(h.name for h in HANDLERS if h.says_own_name) == [
        "homelab", "media_search", "music", "printing", "voice", "voice_profile"]


def test_which_calls_opt_out() -> None:
    found = []
    for path in PACKAGE.rglob("*.py"):
        if "tests" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            # A keyword (`own_words=True`) or a key (`{"own_words": True}`).
            pairs = []
            if isinstance(node, ast.Call):
                pairs = [(k.arg, k.value) for k in node.keywords]
            elif isinstance(node, ast.Dict):
                pairs = [(getattr(k, "value", None), v) for k, v in zip(node.keys, node.values)]
            for name, value in pairs:
                if name == "own_words" and not (
                        isinstance(value, ast.Constant) and value.value is False):
                    found.append(path.relative_to(PACKAGE).as_posix())
    assert sorted(found) == [
        "handlers/chat_mode.py", "handlers/documents.py", "handlers/double_check.py",
        "handlers/intercom.py", "held_announcements.py", "router.py"]
