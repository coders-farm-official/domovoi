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

The secret is NEVER written anywhere (no current.json, no file, no log).
`up` hands it, through the environment only, to two processes: the core and
a tiny loopback RELAY (``python _chat_callback.py serve``) that keeps it in
memory. Card scripts and ``ft.py chat-tool`` / ``vt.py chat-tool`` POST the
tool call to the relay's ``/chat-tool`` (its URL is in current.json as
``chat_tool_url``); the relay adds the header and forwards to this run's
core only. `down` stops the relay with the core.
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import secrets
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

ENV_KEY = "FT_CHAT_CALLBACK"
HEADER = "X-Chat-Callback"
PATH = "/v1/admin/chat-tool"
RELAY_PATH = "/chat-tool"
MAX_BODY = 1 << 20
LOOPBACK = ("127.0.0.1", "localhost", "::1")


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


def check_loopback(url: str) -> str:
    """The relay only ever talks to a core on this machine's loopback."""
    host = urlsplit(url).hostname or ""
    if host not in LOOPBACK:
        raise SystemExit(f"chat relay: {url!r} is not a loopback core")
    return url.rstrip("/")


def relay_cmd(port: int, core_url: str) -> list[str]:
    """argv for `start_detached`; the secret goes in the env as ENV_KEY."""
    return [sys.executable, str(Path(__file__).resolve()), "serve",
            "--port", str(int(port)), "--core", check_loopback(core_url)]


def relay_url(port: int) -> str:
    return f"http://127.0.0.1:{int(port)}{RELAY_PATH}"


def forward(core_url: str, secret: str, body: bytes, timeout: float = 120.0) -> tuple[int, bytes]:
    req = urllib.request.Request(check_loopback(core_url) + PATH, data=body, method="POST",
                                 headers={"content-type": "application/json", HEADER: secret})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError) as e:
        return 502, json.dumps({"detail": f"chat relay: core unreachable ({e})"}).encode()


def make_handler(core_url: str, secret: str):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):          # nothing (and no header) in any log
            pass

        def _send(self, status: int, payload: bytes) -> None:
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):  # noqa: N802
            if self.path != RELAY_PATH:
                return self._send(404, b'{"detail": "not found"}')
            n = int(self.headers.get("content-length") or 0)
            if n <= 0 or n > MAX_BODY:
                return self._send(400, b'{"detail": "chat relay: a JSON body is required"}')
            raw = self.rfile.read(n)
            try:
                body = parse_body(raw.decode("utf-8"))
            except (SystemExit, UnicodeDecodeError) as e:
                return self._send(400, json.dumps({"detail": f"chat relay: {e}"}).encode())
            status, payload = forward(core_url, secret, json.dumps(body).encode("utf-8"))
            self._send(status, payload)

    return Handler


def post_via_relay(url: str | None, body: dict, timeout: float = 120.0) -> tuple[int, str]:
    if not url:
        raise SystemExit("this run has no chat relay (recorded before the harness started one?) "
                         "- `down` and `up` again")
    host = urlsplit(url).hostname or ""
    if host not in LOOPBACK:
        raise SystemExit(f"chat relay url {url!r} is not loopback")
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def serve(port: int, core_url: str) -> None:
    secret = os.environ.pop(ENV_KEY, "")
    if not secret:
        raise SystemExit(f"chat relay: no {ENV_KEY} in the environment")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", int(port)),
                                             make_handler(check_loopback(core_url), secret))
    server.serve_forever()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="loopback relay for POST /v1/admin/chat-tool")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("serve")
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--core", required=True)
    a = ap.parse_args(argv)
    serve(a.port, a.core)


if __name__ == "__main__":
    main()
