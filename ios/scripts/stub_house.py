#!/usr/bin/env python3
"""A tiny stand-in for a Domovoi house, for the store screenshots.

NOT the household test harness (that lives outside this repo) and not a real
core: a loopback HTTP server that answers the reads the app's main screens
make with made-up data (a household called "Demo House", people "Alex" and
"Sam", rooms "Kitchen", "Living room" and "Kids' room"), so the Simulator can
photograph screens that are otherwise only reachable behind a paired house.
Anything it does not know answers 404 and is logged to stderr, so a screen
that comes out empty can be traced to the read it was missing.

    python3 ios/scripts/stub_house.py [--port 6601]

It binds 127.0.0.1 only and never reaches a network. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse


def _iso(delta_min: float = 0) -> str:
    t = datetime.now(timezone.utc) + timedelta(minutes=delta_min)
    return t.strftime("%Y-%m-%dT%H:%M:%S+00:00")


ROOMS = [
    ("kitchen", "Kitchen", "play"),
    ("living-room", "Living room", "pause"),
    ("kids-room", "Kids' room", "stop"),
]

TRACKS = [
    ("Morning Light", "The Test Quartet", "Demo Album"),
    ("Slow River", "The Test Quartet", "Demo Album"),
    ("Paper Boats", "Sam Example", "Small Songs"),
    ("Evening Walk", "Alex Example", "Small Songs"),
    ("Porch Light", "The Test Quartet", "Demo Album"),
    ("Blue Hour", "Sam Example", "Small Songs"),
]

BOOKS = [
    ("The Lantern Road", "A. Writer", "R. Narrator", 7 * 3600 + 1200),
    ("Small Gardens", "B. Author", "C. Reader", 5 * 3600 + 600),
    ("A Winter Ledger", "D. Novelist", "E. Voice", 9 * 3600),
    ("The Quiet Harbour", "F. Storyteller", "G. Speaker", 6 * 3600 + 1800),
]


def rooms() -> list[dict]:
    out = []
    for i, (rid, name, state) in enumerate(ROOMS):
        title, artist, album = TRACKS[i]
        playing = {"state": state, "song": {"title": title, "artist": artist, "album": album,
                                            "duration_sec": 214}, "elapsed_sec": 61 + i * 20}
        out.append({
            "room_id": rid, "room_label": name, "status": "online",
            "last_seen_at": _iso(-1), "sat_type": "voice", "volume": 40 + i * 10,
            "now_playing": playing if state != "stop" else {"state": "stop"},
            "wifi": {"signal_dbm": -52, "mode": "client"},
        })
    return out


def timers() -> dict:
    return {
        "server_now": _iso(), "fires": [],
        "timers": [
            {"id": 1, "label": "Pasta", "expires_at": _iso(8), "created_at": _iso(-2),
             "room_id": "kitchen", "is_reminder": False},
            {"id": 2, "label": "Call the plumber", "expires_at": _iso(95), "created_at": _iso(-30),
             "room_id": "living-room", "is_reminder": True},
        ],
    }


def tracks() -> list[dict]:
    return [{"id": i + 1, "title": t, "artist": a, "album": al, "duration_sec": 200 + i * 7,
             "track_no": i + 1, "year": 2024, "genre": "Folk"} for i, (t, a, al) in enumerate(TRACKS)]


def books() -> list[dict]:
    return [{"id": i + 1, "library_id": "audiobooks", "rel": f"{t}.m4b", "title": t, "author": a,
             "narrator": n, "duration_sec": d, "name": t} for i, (t, a, n, d) in enumerate(BOOKS)]


def people() -> list[dict]:
    return [
        {"id": 1, "name": "Alex", "enrolled": True, "last_seen_at": _iso(-3)},
        {"id": 2, "name": "Sam", "enrolled": True, "last_seen_at": _iso(-40)},
    ]


def event(i: int, title: str, hours: float) -> dict:
    return {"id": i, "title": title, "starts_at": _iso(hours * 60), "ends_at": _iso(hours * 60 + 60),
            "all_day": False, "calendar_name": "Household", "calendar_color": "#f2a618"}


# path -> payload (or a callable returning one). Exact paths only.
ROUTES = {
    "/api/health": lambda: {"status": "ok", "db_reachable": True, "domovoi_reachable": True, "stt": "ok",
                            "tts": "ok", "llm": "ok", "version": "1.6.0"},
    "/api/config": lambda: {"bot_name": "Domovoi", "name": "Demo House", "setup_complete": True,
                            "household_name": "Demo House", "version": "1.6.0"},
    "/api/config/version": lambda: {"version": "1.6.0", "update_available": False},
    "/api/capabilities": lambda: {"capabilities": {}, "plugins": []},
    "/api/satellites": rooms,
    "/api/rooms": rooms,
    "/api/timers/fires": lambda: {"fires": []},
    "/api/timers": timers,
    "/api/plugins": lambda: {"plugins": [{"slug": "radio", "name": "Radio", "enabled": True, "status": "ok"}]},
    "/api/acquisitions": lambda: {"acquisitions": [], "core_reachable": True, "can_fulfill_query": False,
                                  "can_fulfill_url": False},
    "/api/calendar/events": lambda: {"events": [event(1, "Dinner with the Smiths", 5),
                                                event(2, "Piano lesson", 27)]},
    "/api/people": people,
    "/api/music/now-playing": lambda: {"rooms": []},
    "/api/music/library/stats": lambda: {"tracks": len(TRACKS), "albums": 2, "artists": 3},
    "/api/music/library": lambda: {"tracks": tracks(), "total": len(TRACKS), "items": tracks()},
    "/api/music/genres": lambda: {"genres": [{"name": "Folk", "count": len(TRACKS)}]},
    "/api/audiobooks": lambda: {"books": books(), "items": books(), "total": len(BOOKS)},
    "/api/photos": lambda: {"items": [], "total": 0},
    "/api/files": lambda: {"entries": [], "items": []},
    "/api/claim-requests/waiting": lambda: {"requests": []},
    "/api/containers/incidents": lambda: {"incidents": []},
    "/api/music/groups": lambda: {"groups": []},
    "/api/updates/notice": lambda: {"notice": None},
    "/api/house-check": lambda: {"checks": []},
    "/api/guest-wifi": lambda: {"enabled": False},
    "/api/friend-houses": lambda: {"friends": []},
    "/api/auth/status": lambda: {"admin_exists": True, "is_admin": False, "paired": True},
    "/api/photos/settings": lambda: {},
    "/api/photos/memories": lambda: {"memories": []},
    "/api/photos/months": lambda: {"months": []},
    "/api/photos/albums": lambda: {"albums": []},
    "/api/printers": lambda: {"printers": []},
    "/api/files/libraries": lambda: {"libraries": [{"id": "documents", "name": "Documents"},
                                                    {"id": "pictures", "name": "Pictures"}]},
}


class Handler(BaseHTTPRequestHandler):
    server_version = "StubHouse/1"

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def _send(self, code: int, payload: object) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        payload = ROUTES.get(path)
        if payload is None:
            sys.stderr.write(f"stub_house: UNHANDLED GET {self.path}\n")
            self._send(404, {"detail": "not in the stub house"})
            return
        self._send(200, payload() if callable(payload) else payload)

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self._send(200, {"ok": True})

    do_PUT = do_PATCH = do_DELETE = do_POST


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=6601)
    args = ap.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    sys.stderr.write(f"stub_house: listening on 127.0.0.1:{args.port}\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
