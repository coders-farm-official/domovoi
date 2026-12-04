"""The chat-tool callback secret for a throwaway core (ft.py, vt.py).

``POST /v1/admin/chat-tool`` (the endpoint the chat agent's generated proxy
tools call back) requires ``X-Chat-Callback`` carrying the secret the core
minted for THIS boot (``domovoi.admin_auth.chat_callback_secret``). The
product keeps it in memory only: no file, no setting, no environment key.

So the harness picks the secret itself and seeds it into the core's own
process before the app is imported: the ``python -c`` body that boots the
core reads it from :data:`ENV_KEY` (and drops it from the environment, so
nothing the core spawns inherits it), assigns the module global the product
mints lazily, and checks ``chat_callback_secret()`` hands it back. A product
change that renames the global fails the boot loudly instead of leaving
card scripts with a secret that never matches. No product code changes.

The secret lands in ``current.json`` as ``chat_callback`` (with
``chat_callback_header``) for card scripts, and ``ft.py chat-tool`` /
``vt.py chat-tool`` POST with it.
"""

from __future__ import annotations

import json
import secrets

ENV_KEY = "FT_CHAT_CALLBACK"
HEADER = "X-Chat-Callback"
PATH = "/v1/admin/chat-tool"


def new_secret() -> str:
    return secrets.token_hex(32)


def boot_prefix() -> str:
    """Python statements (one line, ``;``-separated) that seed the secret.
    Prepended to the core's ``python -c`` boot body."""
    return (
        "import os as _ft_os; import domovoi.admin_auth as _ft_aa; "
        f"_ft_cb = _ft_os.environ.pop({ENV_KEY!r}, '') or None; "
        "_ft_aa._CHAT_CALLBACK_SECRET = _ft_cb; "
        "assert _ft_cb is None or _ft_aa.chat_callback_secret() == _ft_cb, "
        "'ft harness: could not seed the chat-callback secret (admin_auth changed?)'; "
    )


def parse_body(text: str) -> dict:
    """The ``chat-tool`` subcommand's JSON argument: ``{"tool": name,
    "args": {...}}`` (``args`` optional). Refuses anything else."""
    try:
        body = json.loads(text)
    except json.JSONDecodeError as e:
        raise SystemExit(f"chat-tool expects a JSON object like "
                         f"'{{\"tool\": \"play_music\", \"args\": {{}}}}' ({e})") from e
    if not isinstance(body, dict) or not isinstance(body.get("tool"), str) or not body["tool"]:
        raise SystemExit('chat-tool expects a JSON object with a "tool" name')
    args = body.get("args", {})
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise SystemExit('chat-tool: "args" must be a JSON object')
    return {"tool": body["tool"], "args": args}


def headers(secret: str | None) -> dict:
    if not secret:
        raise SystemExit("this run has no chat-callback secret in current.json "
                         "(recorded before the harness seeded one?) - `down` and `up` again")
    return {"content-type": "application/json", HEADER: secret}
