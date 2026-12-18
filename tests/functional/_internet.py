"""The internet answer for the throwaway tools.

Domovoi asks one question, ``internet_access`` (``always``, ``sometimes``,
``never``, or unset), and under ``never`` its egress gate
(``domovoi/egress.py``) refuses every outbound path, plugin HTTP clients
included. A throwaway starts with the answer ``never`` so a run cannot
reach the internet unless a card asks for it. The helpers here build the
request that sets it and check the read-back; the tools send them.

Stdlib only.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Mapping


#: What ``up --internet`` accepts. ``unset`` leaves the answer unasked.
INTERNET_CHOICES = ("never", "always", "unset")
#: The default for every throwaway: no internet.
INTERNET_DEFAULT = "never"
#: The config field and its environment key (egress.py matches any case).
INTERNET_FIELD = "internet_access"
INTERNET_ENV_KEY = "INTERNET_ACCESS"
#: ``ft.py internet on|off`` in the product's own words.
INTERNET_SWITCH = {"on": "always", "off": "never"}

CONFIG_PATH = "/v1/admin/config"
INTERNET_PATH = "/v1/admin/internet"


def seed_env_file(path: Path, answer: str, pin: str | None, existed_at_up: bool) -> bool:
    """Write ``INTERNET_ACCESS=<answer>`` into the throwaway core's settings
    file BEFORE it boots, so a fresh core never runs with the answer unset
    (it fetched a Piper voice and the wake word in that window). The settings
    file is the same place the admin config API saves the answer, so it is
    not pinned: ``ft.py internet on|off`` and the dashboard still change it.
    Only when the run is about to create that file (never over one that
    existed at `up`), never for ``unset``, never over an ``--env`` pin.
    Returns whether it wrote."""
    if pin is not None or answer == "unset" or existed_at_up or Path(path).exists():
        return False
    if answer not in INTERNET_CHOICES:
        raise ValueError(f"internet answer must be one of {', '.join(INTERNET_CHOICES)} (got {answer!r})")
    Path(path).write_text(f"{INTERNET_ENV_KEY}={answer}\n", encoding="utf-8", newline="\n")
    return True


def internet_config_body(answer: str) -> dict | None:
    """The ``POST /v1/admin/config`` body that sets ``answer``, or None for
    ``unset`` (the config API has no way to clear the answer, and an unset
    run simply never asks)."""
    if answer not in INTERNET_CHOICES:
        raise ValueError(f"internet answer must be one of {', '.join(INTERNET_CHOICES)} (got {answer!r})")
    if answer == "unset":
        return None
    return {"changes": {INTERNET_FIELD: answer}}


def internet_switch(word: str) -> str:
    """``on`` -> ``always``, ``off`` -> ``never``."""
    try:
        return INTERNET_SWITCH[word]
    except KeyError:
        raise ValueError(f"expected on or off (got {word!r})") from None


def expected_answer(answer: str) -> str:
    """What ``GET /v1/admin/internet`` reports once ``answer`` took."""
    return "" if answer == "unset" else answer


def check_config_response(status: int, text: str) -> None:
    """Refuse a config write that did not save the internet answer."""
    if status != 200:
        raise SystemExit(f"setting the internet answer failed ({status}): {text[:300]}")
    try:
        doc = json.loads(text)
    except ValueError:
        raise SystemExit(f"setting the internet answer: not JSON: {text[:300]}") from None
    refused = (doc.get("rejected") or {}).get(INTERNET_FIELD)
    if refused:
        raise SystemExit(f"the core refused the internet answer: {refused}")
    if INTERNET_FIELD not in (doc.get("applied") or []):
        raise SystemExit(f"the core did not apply the internet answer: {text[:300]}")


def check_internet_readback(status: int, text: str, answer: str) -> dict:
    """The parsed ``GET /v1/admin/internet`` document, or a refusal when the
    answer it reports is not ``answer``. ``unset`` is not checked: nothing
    was set, and the document says what the core found."""
    if status != 200:
        raise SystemExit(f"reading the internet answer back failed ({status}): {text[:300]}")
    try:
        doc = json.loads(text)
    except ValueError:
        raise SystemExit(f"reading the internet answer back: not JSON: {text[:300]}") from None
    got = doc.get("answer") or ""
    if answer != "unset" and got != expected_answer(answer):
        raise SystemExit(
            f"the internet answer did not take: asked for {answer!r}, the core reports {got or 'unset'!r}"
            + (f" (locked by {doc.get('answer_source')})" if doc.get("answer_locked") else ""))
    return doc


def pinned_internet(environ: Mapping[str, str]) -> str | None:
    """The ``INTERNET_ACCESS`` value ``environ`` pins (any case), or None."""
    for key, value in environ.items():
        if key.upper() == INTERNET_ENV_KEY:
            return value
    return None


def without_internet_pin(environ: Mapping[str, str]) -> dict[str, str]:
    """``environ`` minus any ``INTERNET_ACCESS`` (any case): an answer the
    developer's shell happens to carry must not pin the throwaway's."""
    return {k: v for k, v in environ.items() if k.upper() != INTERNET_ENV_KEY}


def internet_record(answer: str, *, pinned: bool, how: str, read_back: str | None = None) -> dict:
    """The ``internet`` field a tool writes into current.json."""
    return {"requested": answer, "answer": read_back if read_back is not None else expected_answer(answer),
            "pinned": pinned, "how": how}
