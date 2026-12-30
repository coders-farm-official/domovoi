"""What Domovoi asks of the Ollama it upgraded, against a real one
(scripts/dev/ollama-upgrade-real.sh). Standard library only.

``digest MODEL SHA``: ``/api/tags`` lists MODEL at that digest.
``chat MODEL``: a plain reply, the ``/api/ps`` fields Domovoi reads, and a
call with tools shaped like the router's, keywords Ollama used to drop
(``minimum``, ``maximum``, ``default``) included.
"""

from __future__ import annotations

import json
import sys
import urllib.request

API = "http://127.0.0.1:11434"


def ask(path: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(API + path, data=json.dumps(body).encode() if body else None,
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=600) as response:
        return json.load(response)


def chat(model: str, text: str, **extra: object) -> dict:
    return ask("/api/chat", {"model": model, "stream": False, "think": False, "keep_alive": "5m",
                             "options": {"temperature": 0, "num_ctx": 4096},
                             "messages": [{"role": "user", "content": text}], **extra})["message"]


TOOLS = [{"type": "function", "function": {
    "name": "play_music", "description": "Play music in a room.",
    "parameters": {"type": "object", "required": ["query"], "properties": {
        "query": {"type": "string", "description": "What to play."},
        "count": {"type": "integer", "minimum": 1, "maximum": 10},
        "when": {"type": "string", "default": "recently", "enum": ["recently", "ever"]}}}}}]


def main(argv: list[str]) -> None:
    what, model = argv[0], argv[1]
    if what == "digest":
        found = {m["name"]: m["digest"] for m in ask("/api/tags")["models"]}
        assert found.get(model) == argv[2], found
        print(f"ok: {model} is listed at {argv[2][:12]}")
        return
    reply = chat(model, "Say hello in one short sentence.")
    assert reply.get("content", "").strip(), reply
    print("ok: /api/chat answered:", reply["content"].strip()[:120])
    loaded = [m for m in ask("/api/ps")["models"] if m["name"] == model]
    assert loaded, "the model is not listed as loaded"
    row = loaded[0]
    for field in ("size", "size_vram", "context_length", "expires_at"):
        assert field in row, f"/api/ps has no {field}: {sorted(row)}"
    assert row["size"] > 0 and row["context_length"] == 4096, row
    print("ok: /api/ps:", {k: row[k] for k in ("size", "size_vram", "context_length", "expires_at")})
    reply = chat(model, "Play two jazz songs.", tools=TOOLS)
    calls = reply.get("tool_calls") or []
    for call in calls:
        assert isinstance(call["function"]["name"], str) and isinstance(call["function"]["arguments"], dict), call
    assert calls or reply.get("content", "").strip(), reply
    print("ok: the call with tools was accepted:", json.dumps(calls or reply["content"][:120])[:300])


if __name__ == "__main__":
    main(sys.argv[1:])
