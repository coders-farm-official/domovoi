"""Nothing in the repo may ``source`` domovoi/.env (or a plugin's
``<slug>.env``) in a shell. The writer's quoting is exact for python-dotenv
and Compose, not for a shell: a value holding a quote together with ``$``,
a backtick or an ending backslash would run what follows it. Read the file
instead (python-dotenv, ``python -m domovoi.config_env_writer --get KEY``);
the core reads it by itself, so a command that starts it needs nothing."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

# A file whose name is, or ends in, ".env"; or a variable that names one.
_FILE = r"""["']?(?:[^\s"';&|`)]*\.env(?![\w.-])|\$\{?\w*(?i:env_?file)\w*\}?)"""
# Where a shell command can start.
_START = r"""(?:^\s*(?:\$\s+|-\s+)?|&&\s*|\|\|\s*|[;({`]\s*|-l?c\s+["']|[=,(\[]\s*["']|\b(?:then|do|RUN)\s+)"""
_SOURCES = re.compile(
    rf"""{_START}(?:source|\.)\s+{_FILE}"""
    r"""|\beval\b.*\.env(?![\w.-])"""
    r"""|\bexport\s+\$\(.*\.env(?![\w.-])"""
)


def sources_env(line: str) -> bool:
    return _SOURCES.search(line) is not None


@pytest.mark.parametrize("line", [
    "source domovoi/.env",
    "  . .env",
    "cd /opt/domovoi && set -a && . domovoi/.env && set +a",
    'sh -c \'. "$CHECKOUT/domovoi/.env"; run\'',
    "$ source ~/.domovoi/plugins/radio.env",
    '. "$ENV_FILE"',
    'source "${env_file}"',
    "export $(grep -v '^#' domovoi/.env | xargs)",
    'eval "$(cat domovoi/.env)"',
    "run `source .env` first",
    'let script = ". domovoi/.env; exec x"',
    '["sh", "-c", ". domovoi/.env"]',
])
def test_the_check_sees_a_shell_reading_the_file(line: str) -> None:
    assert sources_env(line)


@pytest.mark.parametrize("line", [
    "source C:/tools/dead_env.sh",
    'source "$WORK/emsdk/emsdk_env.sh"',
    ". .venv/bin/activate",
    "source .env.example.sh",
    "The answer is saved. .env is read at boot.",
    "the source of truth is domovoi/.env",
    'DOMOVOI_ENV_FILE="$CHECKOUT/domovoi/.env" bash "$f"',
])
def test_the_check_leaves_other_lines_alone(line: str) -> None:
    assert not sources_env(line)


def test_nothing_in_the_repo_sources_an_env_file() -> None:
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    tracked = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True,
        timeout=60, **flags,
    ).stdout.decode("utf-8").split("\0")
    me = Path(__file__).resolve()
    found: list[str] = []
    for name in filter(None, tracked):
        path = REPO / name
        if not path.is_file() or path.resolve() == me or path.stat().st_size > 2_000_000:
            continue
        data = path.read_bytes()
        if b"\0" in data or b".env" not in data.lower() and b"env_file" not in data.lower():
            continue
        for n, line in enumerate(data.decode("utf-8", "replace").split("\n"), 1):
            if sources_env(line):
                found.append(f"{name}:{n}: {line.strip()[:160]}")
    assert found == []
