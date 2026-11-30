"""Keep icon-only close, remove, and cancel buttons accessible."""

import re
from pathlib import Path


def test_x_buttons_have_accessible_labels():
    static = Path(__file__).resolve().parents[2] / "web" / "static"
    missing = []
    # JSX handlers can contain =>, so scan through the self-closing delimiter.
    for path in sorted(static.glob("*.jsx")):
        source = path.read_text(encoding="utf-8")
        for button in re.finditer(r"<IconButton\b(?:(?!<IconButton\b).)*?/>", source, re.S):
            props = button.group()
            if re.search(r"""\sname\s*=\s*["']x["']""", props) and not re.search(r"\saria-label\s*=", props):
                line = source.count("\n", 0, button.start()) + 1
                missing.append(f"{path.name}:{line}")
    assert not missing, "Missing aria-label: " + ", ".join(missing)
