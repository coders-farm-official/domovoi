"""The web half of CORE-4 — the dashboard's ordinary mutations answer to a
HOUSEHOLD credential, and the code-adjacent or destructive ones to the
admin tier. Saving a document is on the household side (2026-09-24);
deleting one, and zipping a whole selection, are not.

Two halves, both DB-free:

* a **route-table** assertion, one test per route, naming the tier every
  mutation this batch moved is expected to wear. It reads the live
  dependency trees, so a gate that is deleted or downgraded fails here
  even if nobody ever calls the endpoint;
* a **gate matrix** per route family, driven through the real web app
  with the fake auth primitives from :mod:`domovoi.tests.auth_testkit`.
  For each family: no credential is 401, the household token gets
  through, an admin Bearer gets through, the dashboard cookie alone is
  403, and a fresh install keeps its pre-setup LAN grace. On the
  admin-tier families the household token is 401 as well — that is the
  whole point of having two tiers.

"Gets through" is proved by REACHING the handler, not by writing
anything: each module's database session (or its hop to the core) is
replaced with a marker that raises. So an allowed call raises the marker
and a refused one never touches it, which is also the proof that the
refusal happened before any side effect.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from domovoi import admin_auth
from domovoi.tests.auth_testkit import (
    COOKIE,
    HEADER,
    _db,  # noqa: F401 — fixture
    bearer,
    claim_admin,
    claim_admin_with_cookie,
    db_device_token,
    install_fake_db,
    web_app,
    web_client,
)
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_route_auth_matrix import ROUTES, _dependency_calls

BROWSER = {"X-Requested-With": "XMLHttpRequest"}
ADMIN_TOKEN = "admin-session-token"
DEVICE_TOKEN = "d3v1ce-t0ken"

# ─── What tier each route this batch moved is expected to wear ────────────

DEVICE_TIER = [
    # music: playing, queueing, tagging, uploading, cancelling an acquisition
    ("PATCH", "/api/music/library/{track_id}"),
    ("POST", "/api/music/library/upload"),
    ("DELETE", "/api/music/acquisitions/{acq_id}"),
    ("POST", "/api/music/now-playing/{room_id}/favorite"),
    ("POST", "/api/music/play"),
    ("POST", "/api/music/play-playlist"),
    ("POST", "/api/music/add-by-query"),
    ("POST", "/api/music/play-track"),
    ("POST", "/api/music/play-tracks"),
    # The queue's add / remove / move take a guest on a playing room too
    # (GUEST_TIER below); clear stops the room and stays here.
    ("POST", "/api/music/queue/{room_id}/clear"),
    # listen along (1.5.0): a paired phone plays a room's music itself;
    # never a guest's
    ("POST", "/api/music/listen/join"),
    ("POST", "/api/music/listen/leave"),
    ("POST", "/api/music/listen/heartbeat"),
    # devices: a client introducing itself, and renaming itself
    ("POST", "/api/devices/register"),
    ("PATCH", "/api/devices/{device_id}"),
    # claim approval (1.5.0): the asker and the approvers prove themselves
    # by their device keys inside; an admin Bearer passes the gate too
    ("POST", "/api/devices/{device_id}/claim-requests"),
    ("DELETE", "/api/devices/{device_id}/claim-requests/{request_id}"),
    ("POST", "/api/claim-requests/{request_id}/answer"),
    # people: a person's own memories, favorites and preferences
    ("POST", "/api/people/{person_id}/memories"),
    ("PATCH", "/api/people/{person_id}/memories/{memory_id}"),
    ("DELETE", "/api/people/{person_id}/memories/{memory_id}"),
    ("POST", "/api/people/{person_id}/favorites"),
    ("DELETE", "/api/people/{person_id}/favorites/{favorite_id}"),
    ("PATCH", "/api/people/{person_id}/preferences"),
    # satellites: the household verbs (the core names the same tier)
    ("PATCH", "/api/satellites/{room_id}"),
    ("DELETE", "/api/satellites/{room_id}/timers/{timer_id}"),
    ("POST", "/api/satellites/{room_id}/announce"),
    ("POST", "/api/satellites/announce-all"),
    ("POST", "/api/satellites/{room_id}/volume"),
    # "Only reminders for this device": it only makes a room say less
    ("PUT", "/api/satellites/{room_id}/timer-announcements"),
    # calendar
    ("POST", "/api/calendar/events"),
    ("PATCH", "/api/calendar/events/{event_id}"),
    ("DELETE", "/api/calendar/events/{event_id}"),
    # lists (V048): the household's to-do, shopping and named lists
    ("POST", "/api/lists"),
    ("PATCH", "/api/lists/{list_id}"),
    ("DELETE", "/api/lists/{list_id}"),
    ("POST", "/api/lists/{list_id}/items"),
    ("PATCH", "/api/lists/{list_id}/items/{item_id}"),
    ("DELETE", "/api/lists/{list_id}/items/{item_id}"),
    ("PUT", "/api/lists/{list_id}/items/order"),
    ("POST", "/api/lists/{list_id}/clear-done"),
    # version: a check only fetches and reports
    ("POST", "/api/config/version/check"),
    # playlists
    ("POST", "/api/playlists"),
    ("PATCH", "/api/playlists/{playlist_id}"),
    ("PATCH", "/api/playlists/{playlist_id}/order"),
    ("DELETE", "/api/playlists/{playlist_id}"),
    ("POST", "/api/playlists/{playlist_id}/tracks"),
    ("DELETE", "/api/playlists/{playlist_id}/tracks/{track_id}"),
    # a household copy of a playlist (how one made from files is changed, V058)
    ("POST", "/api/playlists/{playlist_id}/copy"),
    # podcasts + audiobooks
    ("DELETE", "/api/podcasts/subscriptions/{sub_id}"),
    ("POST", "/api/podcasts/positions/{episode_id}"),
    ("POST", "/api/audiobooks/reindex"),
    ("POST", "/api/audiobooks/{book_id}/position"),
    # chat
    ("POST", "/api/chat/threads"),
    ("PATCH", "/api/chat/threads/{thread_id}"),
    ("DELETE", "/api/chat/threads/{thread_id}"),
    ("POST", "/api/chat/threads/{thread_id}/messages"),
    # a voice turn from the app's chat mic; the core hop takes the same
    # credential again, with no pre-setup grace (test_phone_voice.py)
    ("POST", "/api/chat/threads/{thread_id}/voice"),
    ("POST", "/api/chat/uploads"),
    # news
    ("POST", "/api/news/people/{person_id}/topics"),
    ("DELETE", "/api/news/topics/{topic_id}"),
    ("DELETE", "/api/news/topics/{topic_id}/feeds/{feed_id}"),
    ("POST", "/api/news/items/{item_id}/favorite"),
    ("POST", "/api/news/poll"),
    # documents: SAVING is a household action (2026-09-24) — creating a
    # file, uploading one, writing a text file or a sheet, saving a
    # drawing. Deleting one is not; it is in ADMIN_TIER below.
    ("POST", "/api/documents/create"),
    ("POST", "/api/documents/upload"),
    ("PUT", "/api/documents/text/{rel_path:path}"),
    ("PUT", "/api/documents/sheet/{rel_path:path}"),
    ("POST", "/api/documents/drawings/write"),
    # the live document editor's saves (formatted documents, markdown, Word)
    ("PUT", "/api/documents/doc/{rel_path:path}"),
    ("POST", "/api/documents/doc-save-as"),
    # files: the ordinary writes, including into core:documents
    ("POST", "/api/files/upload"),
    ("POST", "/api/files/import"),
    ("POST", "/api/files/move"),
]

ADMIN_TIER = [
    # library-wide jobs and the physical/code-adjacent satellite verbs —
    # the core routes behind each of these are admin-gated too.
    ("POST", "/api/music/library/reindex"),
    ("POST", "/api/music/library/enrich"),
    ("POST", "/api/music/library/enrich/repair"),
    # library tools (V058): they move files into the trash, rename songs
    # and change the pictures in files.
    ("POST", "/api/music/library-tools/duplicates/resolve"),
    ("POST", "/api/music/library-tools/duplicates/keep-both"),
    ("POST", "/api/music/library-tools/trash/{item_id}/restore"),
    ("POST", "/api/music/library-tools/review/{track_id}/apply"),
    ("POST", "/api/music/library-tools/review/{track_id}/skip"),
    ("POST", "/api/music/library-tools/cover-art/{track_id}/undo"),
    # the one-off names repair from the cover check: it writes into files.
    ("POST", "/api/music/library-tools/cover-art/names/preview"),
    ("POST", "/api/music/library-tools/cover-art/names"),
    ("POST", "/api/music/library-tools/cover-art/names/undo-run"),
    ("POST", "/api/music/library-tools/cover-art/names/{track_id}/undo"),
    ("POST", "/api/satellites/{room_id}/restart"),
    ("POST", "/api/satellites/{room_id}/display"),
    ("POST", "/api/satellites/{room_id}/voice"),
    ("POST", "/api/satellites/{room_id}/diagnostics"),
    ("POST", "/api/satellites/{room_id}/diagnostics/{probe}"),
    # the verbs that destroy something, or hand back a whole library in
    # one response. Widening SAVE to the household did not widen these.
    ("POST", "/api/documents/delete"),
    ("POST", "/api/documents/download-zip"),
    ("POST", "/api/files/delete"),
    # renaming a person changes who the household's history and memories
    # answer to, and is where two people with one name get told apart
    # (one name, one person, 2026-10-15) — beside deleting one.
    ("PATCH", "/api/people/{person_id}"),
    # claim approval (1.5.0): lifting a "no"'s wait, moving an old id's
    # chats to a device's new one, and letting new people add themselves.
    ("DELETE", "/api/admin/claim-blocks/{person_id}/{device_id}"),
    # "no to all" waiting "Someone new" asks (the handler also wants a
    # live Bearer, never the pre-setup window, as a single answer does).
    ("POST", "/api/admin/claim-requests/decline-new"),
    ("PUT", "/api/people/self-add"),
]

# FE-3: the video satellite's kiosk renders unattended, so its transport
# row stays open. Pinned here as well as in
# test_kiosk_surface_is_documented.py, because this is the module a reader
# comes to asking "why is that one not gated?".
KIOSK_OPEN = [
    ("POST", "/api/music/pause/{room_id}"),
    ("POST", "/api/music/resume/{room_id}"),
    ("POST", "/api/music/stop/{room_id}"),
    ("POST", "/api/music/skip/{room_id}"),
]

# The device tier AND a guest on a playing room (owner decisions
# 2026-10-10): music_queue.require_device_or_guest runs require_device
# inside it for any caller holding a credential, and passes a guest
# through to the core, which alone can see whether the room is playing.
# test_guest_queue.py pins the guest half.
GUEST_TIER = [
    ("POST", "/api/music/queue/{room_id}/add"),
    ("POST", "/api/music/queue/{room_id}/remove"),
    ("POST", "/api/music/queue/{room_id}/move"),
    ("POST", "/api/music/previous/{room_id}"),
]

_WEB_ROUTES = {(m, p): d for a, m, p, d in ROUTES if a == "web"}


def _gates(method: str, path: str) -> list[Any]:
    assert (method, path) in _WEB_ROUTES, f"{method} {path} is missing from the web app"
    return list(_dependency_calls(_WEB_ROUTES[(method, path)]))


@pytest.mark.parametrize(
    ("method", "path"), DEVICE_TIER, ids=[f"{m} {p}" for m, p in DEVICE_TIER]
)
def test_the_daily_mutations_are_on_the_device_tier(method, path) -> None:
    calls = _gates(method, path)
    assert admin_auth.require_device in calls, (
        f"{method} {path} is an ordinary household action — it must depend on "
        f"require_device (the household token OR an admin Bearer)"
    )


@pytest.mark.parametrize(
    ("method", "path"), GUEST_TIER, ids=[f"{m} {p}" for m, p in GUEST_TIER]
)
def test_the_guest_capable_mutations_wear_the_guest_gate(method, path) -> None:
    from web.backend.api import music_queue

    calls = _gates(method, path)
    assert music_queue.require_device_or_guest in calls
    assert admin_auth.require_admin_mutation not in calls


@pytest.mark.parametrize(
    ("method", "path"), ADMIN_TIER, ids=[f"{m} {p}" for m, p in ADMIN_TIER]
)
def test_the_code_adjacent_mutations_are_on_the_admin_tier(method, path) -> None:
    calls = _gates(method, path)
    assert admin_auth.require_admin_mutation in calls, (
        f"{method} {path} matches an admin-gated core route — it must depend "
        f"on require_admin_mutation so both hops name the same tier"
    )
    assert admin_auth.require_device not in calls, (
        f"{method} {path} must not also accept the household token"
    )


# Delta review N5 (2026-10-16): the security tier at both hops, no
# pre-setup grace — pulling new code, and clearing a tamper incident (it
# lifts the container guard's freeze).
SECURITY_TIER = [
    ("POST", "/api/config/version/pull"),
    # The put-back after a refused update (R7F-UPDATE-1).
    ("POST", "/api/config/version/put-back"),
    ("POST", "/api/containers/incidents/{incident_id}/clear"),
    # A room's settings decide when and how long its microphone listens.
    ("PATCH", "/api/satellites/{room_id}/config"),
    # The re-match and the undo of song recognition's name changes
    # (2026-11-28): library-wide rewrites the owner approves.
    ("POST", "/api/music/library/enrich/rematch"),
    ("POST", "/api/music/library/tag-changes/undo"),
    # Moving an old id's private chats to a device's new one (claim
    # approval, review of 3eaa34a6): never the pre-setup grace.
    ("POST", "/api/admin/devices/move"),
]

# Their reads: the batches of name changes, and the re-match job.
SECURITY_READS = [
    ("GET", "/api/music/library/tag-changes"),
    ("GET", "/api/music/library/enrich/rematch/status"),
]


@pytest.mark.parametrize(
    ("method", "path"), SECURITY_TIER, ids=[f"{m} {p}" for m, p in SECURITY_TIER]
)
def test_pulling_code_and_lifting_the_freeze_are_on_the_security_tier(method, path) -> None:
    calls = _gates(method, path)
    assert admin_auth.require_admin_security in calls
    assert admin_auth.require_admin_mutation not in calls
    assert admin_auth.require_device not in calls


@pytest.mark.parametrize(
    ("method", "path"), SECURITY_READS, ids=[f"{m} {p}" for m, p in SECURITY_READS]
)
def test_the_name_change_reads_are_security_reads(method, path) -> None:
    # ROUTES holds the mutations only: walk the web app's GETs here.
    from domovoi.tests.route_walk import iter_route_contexts
    from web.backend.main import app as web_app

    found = [rc for rc in iter_route_contexts(web_app.routes)
             if getattr(rc, "path", None) == path and method in (getattr(rc, "methods", None) or ())]
    assert found, f"{method} {path} is missing from the web app"
    calls = list(_dependency_calls(found[0].dependant))
    assert admin_auth.require_admin_security_read in calls
    assert admin_auth.require_admin_read not in calls
    assert admin_auth.require_device_read not in calls


@pytest.mark.parametrize(
    ("method", "path"), KIOSK_OPEN, ids=[f"{m} {p}" for m, p in KIOSK_OPEN]
)
def test_the_kiosk_transport_row_is_still_open(method, path) -> None:
    """FE-3 is a product decision, not an oversight. If one of these grows
    a gate, the kiosk loses a button — change the decision first."""
    calls = _gates(method, path)
    assert admin_auth.require_device not in calls
    assert admin_auth.require_admin_mutation not in calls


# ─── The gate matrix, family by family ────────────────────────────────────


class Reached(BaseException):
    """Raised by the markers below when a request gets past the gate.

    Deliberately a ``BaseException``: several handlers wrap their work in
    ``except Exception`` and would otherwise swallow the proof.
    """


# family -> (method, path, json body, module, the attribute to mark).
# The marked attribute is whatever that handler touches FIRST once the
# gate lets it through: its database session, or its hop to the core.
DEVICE_FAMILIES = {
    "music": ("POST", "/api/music/play", {"room_id": "kitchen", "query": "x"},
              "music", "post_admin"),
    # Clear: the queue verb a guest never gets (add / remove / move answer
    # a credential-less caller as a guest — test_guest_queue.py).
    "music-queue": ("POST", "/api/music/queue/kitchen/clear",
                    {"device_id": "browser-abc"},
                    "music_queue", "session_scope"),
    "devices": ("POST", "/api/devices/register", {"device_id": "browser-abc"},
                "devices", "session_scope"),
    "people": ("POST", "/api/people/1/memories", {"body": "milk"},
               "people", "session_scope"),
    "satellites": ("POST", "/api/satellites/kitchen/volume", {"level": 30},
                   "satellites", "post_admin"),
    "calendar": ("POST", "/api/calendar/events",
                 {"title": "dinner", "starts_at": "2026-09-22T18:00:00Z"},
                 "calendar", "session_scope"),
    "version-check": ("POST", "/api/config/version/check", None,
                      "config", "post_admin"),
    "playlists": ("POST", "/api/playlists", {"name": "road trip"},
                  "playlists", "session_scope"),
    "podcasts": ("POST", "/api/podcasts/positions/1",
                 {"device_id": "browser-abc", "position_sec": 12},
                 "podcasts", "session_scope"),
    "audiobooks": ("POST", "/api/audiobooks/1/position",
                   {"device_id": "browser-abc", "position_sec": 12},
                   "audiobooks", "session_scope"),
    "chat": ("POST", "/api/chat/threads", {"title": "hello"},
             "chat", "session_scope"),
    "news": ("POST", "/api/news/poll", None, "news", "session_scope"),
}

ADMIN_FAMILIES = {
    "music-reindex": ("POST", "/api/music/library/reindex", None,
                      "music", "post_admin"),
    "music-enrich": ("POST", "/api/music/library/enrich", None,
                     "music", "post_admin"),
    "music-enrich-repair": ("POST", "/api/music/library/enrich/repair", None,
                            "music", "post_admin"),
    "satellite-restart": ("POST", "/api/satellites/kitchen/restart", None,
                          "satellites", "post_admin"),
    "satellite-display": ("POST", "/api/satellites/kitchen/display",
                          {"action": "off"}, "satellites", "post_admin"),
    "people-rename": ("PATCH", "/api/people/1", {"name": "Sam"},
                      "people", "session_scope"),
}

_DEVICE_IDS = sorted(DEVICE_FAMILIES)
_ADMIN_IDS = sorted(ADMIN_FAMILIES)


@pytest.fixture
def mark_reached(monkeypatch):
    """Replace every module's first side effect with a marker, and return
    the recorder. A call that gets past a gate raises :class:`Reached`; a
    call that does not never touches the marker, which is the proof that
    the refusal landed before anything was written or proxied."""
    from web.backend import api as web_api

    seen: list[str] = []

    @asynccontextmanager
    async def marked_session():
        seen.append("session")
        raise Reached("reached the database")
        yield  # pragma: no cover

    async def marked_hop(*a, **kw):
        seen.append("hop")
        raise Reached("reached the core hop")

    families = list(DEVICE_FAMILIES.values()) + list(ADMIN_FAMILIES.values())
    for _m, _p, _b, module_name, attr in families:
        module = getattr(web_api, module_name)
        replacement = marked_session if attr == "session_scope" else marked_hop
        monkeypatch.setattr(module, attr, replacement)
    return seen


def _client(extra_headers: dict[str, str] | None = None, **kw) -> AsyncClient:
    """The web app, spoken to the way a browser speaks to it: every write
    carries ``X-Requested-With`` (the middleware refuses one without it),
    plus whatever credential this case is testing."""
    return AsyncClient(
        transport=ASGITransport(app=web_app), base_url="http://test",
        headers={**BROWSER, **(extra_headers or {})}, **kw,
    )


async def _send(client: AsyncClient, method: str, path: str, body):
    return await client.request(method, path, json=body)


def _spec(family: str) -> tuple[str, str, Any]:
    spec = DEVICE_FAMILIES.get(family) or ADMIN_FAMILIES[family]
    return spec[0], spec[1], spec[2]


@pytest.mark.parametrize("family", _DEVICE_IDS + _ADMIN_IDS)
@pytest.mark.asyncio
async def test_no_credential_is_refused(family, monkeypatch, mark_reached) -> None:
    """Signed out, unpaired, on the LAN: 401, and nothing was touched."""
    install_fake_db(
        monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN
    )
    method, path, body = _spec(family)
    async with _client() as c:
        r = await _send(c, method, path, body)
    assert r.status_code == 401, r.text
    assert mark_reached == []


@pytest.mark.parametrize("family", _DEVICE_IDS + _ADMIN_IDS)
@pytest.mark.asyncio
async def test_the_dashboard_cookie_alone_is_refused(
    family, monkeypatch, mark_reached
) -> None:
    """A cookie renders GET state and never authorizes a change: 403 on
    both tiers."""
    install_fake_db(
        monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN
    )
    method, path, body = _spec(family)
    async with _client(cookies={COOKIE: ADMIN_TOKEN}) as c:
        r = await _send(c, method, path, body)
    assert r.status_code == 403, r.text
    assert mark_reached == []


@pytest.mark.parametrize("family", _DEVICE_IDS)
@pytest.mark.asyncio
async def test_the_household_token_gets_through(
    family, monkeypatch, mark_reached
) -> None:
    """A paired phone or browser does the daily thing without the admin
    password."""
    install_fake_db(
        monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN
    )
    method, path, body = _spec(family)
    async with _client({HEADER: DEVICE_TOKEN}) as c:
        with pytest.raises(Reached):
            await _send(c, method, path, body)


@pytest.mark.parametrize("family", _DEVICE_IDS)
@pytest.mark.asyncio
async def test_a_stale_household_token_is_refused(
    family, monkeypatch, mark_reached
) -> None:
    """A token read before the admin claim rotated it is not a
    credential."""
    install_fake_db(
        monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN
    )
    method, path, body = _spec(family)
    async with _client({HEADER: "stale-token"}) as c:
        r = await _send(c, method, path, body)
    assert r.status_code == 401, r.text
    assert mark_reached == []


@pytest.mark.parametrize("family", _DEVICE_IDS + _ADMIN_IDS)
@pytest.mark.asyncio
async def test_an_admin_bearer_gets_through(
    family, monkeypatch, mark_reached
) -> None:
    """The admin tier is a superset of the device tier, so one Bearer
    works everywhere."""
    install_fake_db(
        monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN
    )
    method, path, body = _spec(family)
    async with _client(bearer(ADMIN_TOKEN)) as c:
        with pytest.raises(Reached):
            await _send(c, method, path, body)


@pytest.mark.parametrize("family", _ADMIN_IDS)
@pytest.mark.asyncio
async def test_the_household_token_is_not_enough_for_the_admin_tier(
    family, monkeypatch, mark_reached
) -> None:
    """Restarting a satellite, rewriting its config, driving its screen,
    re-walking the library or pulling code is not a daily action — the
    household token does not buy it."""
    install_fake_db(
        monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN
    )
    method, path, body = _spec(family)
    async with _client({HEADER: DEVICE_TOKEN}) as c:
        r = await _send(c, method, path, body)
    assert r.status_code == 401, r.text
    assert mark_reached == []


@pytest.mark.parametrize("family", _DEVICE_IDS + _ADMIN_IDS)
@pytest.mark.asyncio
async def test_a_fresh_install_keeps_its_grace(
    family, monkeypatch, mark_reached
) -> None:
    """Before anyone has claimed the admin password the whole surface is
    open on the LAN — that is what makes a first boot, and a throwaway
    test instance, usable before there is a credential to hold."""
    install_fake_db(monkeypatch, admin=False)
    method, path, body = _spec(family)
    async with _client() as c:
        with pytest.raises(Reached):
            await _send(c, method, path, body)


SECURITY_FAMILIES = {
    "version-pull": ("POST", "/api/config/version/pull", None, "config", "post_admin"),
    "version-put-back": ("POST", "/api/config/version/put-back",
                         {"checkout_sha": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "installed_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}, "config", "post_admin"),
    "incident-clear": ("POST", "/api/containers/incidents/1/clear", {"note": "ours"},
                       "containers", "post_admin"),
    "satellite-config": ("PATCH", "/api/satellites/kitchen/config",
                         {"changes": {"volume": 3}}, "satellites", "post_admin"),
}


@pytest.fixture
def mark_security_hops(monkeypatch):
    from web.backend import api as web_api

    seen: list[str] = []

    async def marked_hop(*a, **kw):
        seen.append("hop")
        raise Reached("reached the core hop")

    for _m, _p, _b, module_name, attr in SECURITY_FAMILIES.values():
        monkeypatch.setattr(getattr(web_api, module_name), attr, marked_hop)
    return seen


@pytest.mark.parametrize("family", sorted(SECURITY_FAMILIES))
@pytest.mark.asyncio
async def test_pulling_code_and_lifting_the_freeze_wait_for_setup(
    family, monkeypatch, mark_security_hops
) -> None:
    """N5: before setup, 501 and no hop to the core; after it, only an
    admin Bearer gets through (not the household token, not the cookie)."""
    method, path, body = SECURITY_FAMILIES[family][:3]
    install_fake_db(monkeypatch, admin=False, device_token=DEVICE_TOKEN)
    async with _client() as c:
        assert (await _send(c, method, path, body)).status_code == 501
    async with _client({HEADER: DEVICE_TOKEN}) as c:
        assert (await _send(c, method, path, body)).status_code == 501
    assert mark_security_hops == []
    install_fake_db(
        monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN
    )
    async with _client() as c:
        assert (await _send(c, method, path, body)).status_code == 401
    async with _client({HEADER: DEVICE_TOKEN}) as c:
        assert (await _send(c, method, path, body)).status_code == 401
    async with _client(cookies={COOKIE: ADMIN_TOKEN}) as c:
        assert (await _send(c, method, path, body)).status_code == 403
    assert mark_security_hops == []
    async with _client(bearer(ADMIN_TOKEN)) as c:
        with pytest.raises(Reached):
            await _send(c, method, path, body)


@pytest.mark.asyncio
async def test_a_write_without_the_preflight_header_never_reaches_a_gate(
    monkeypatch, mark_reached
) -> None:
    """The CSRF backstop still runs first: no ``X-Requested-With`` is 403
    from the middleware, whatever credential the caller holds."""
    install_fake_db(
        monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN
    )
    async with AsyncClient(
        transport=ASGITransport(app=web_app), base_url="http://test",
        headers={HEADER: DEVICE_TOKEN},
    ) as c:
        r = await c.post("/api/playlists", json={"name": "road trip"})
    assert r.status_code == 403
    assert mark_reached == []


# ─── The same matrix end-to-end, against a real database ──────────────────
#
# The fakes above prove the dependency logic; this proves the credentials
# themselves. It claims the admin through the real setup endpoint (which
# ROTATES the household token), reads the surviving token out of
# ``household_device_tokens``, and drives two PROXY routes — so the only
# thing behind the gate is a hop to a core that isn't there. Past the gate
# that hop answers 502/504 and nothing is written either way.

DB_DEVICE_ROUTE = ("POST", "/api/satellites/kitchen/volume", {"level": 30})
DB_ADMIN_ROUTE = ("POST", "/api/satellites/kitchen/restart", None)


@requires_db
@pytest.mark.asyncio
async def test_the_real_household_token_works_and_nothing_else_does(_db) -> None:
    async with web_client() as setup:
        admin, admin_cookie = await claim_admin_with_cookie(setup)
    token = await db_device_token()
    assert token, "setup should have minted a household token"

    method, path, body = DB_DEVICE_ROUTE
    async with _client() as anon:
        assert (await anon.request(method, path, json=body)).status_code == 401
    async with _client({HEADER: "0" * 64}) as stale:
        r = await stale.request(method, path, json=body)
        assert r.status_code == 401, r.text
    async with _client(cookies={COOKIE: admin_cookie}) as cookie_only:
        r = await cookie_only.request(method, path, json=body)
        assert r.status_code == 403, r.text
    async with _client({HEADER: token}) as paired:
        r = await paired.request(method, path, json=body)
        assert r.status_code not in (401, 403), r.text
    async with _client(bearer(admin)) as operator:
        r = await operator.request(method, path, json=body)
        assert r.status_code not in (401, 403), r.text


@requires_db
@pytest.mark.asyncio
async def test_the_real_household_token_does_not_buy_the_admin_tier(_db) -> None:
    async with web_client() as setup:
        admin = await claim_admin(setup)
    token = await db_device_token()
    assert token

    method, path, body = DB_ADMIN_ROUTE
    async with _client({HEADER: token}) as paired:
        r = await paired.request(method, path, json=body)
        assert r.status_code == 401, r.text
    async with _client(bearer(admin)) as operator:
        r = await operator.request(method, path, json=body)
        assert r.status_code not in (401, 403), r.text
