"""Four bugs Testing's web board found on main (2026-12-04, for 1.5.1).

1. IconButton had no ``type``: an icon button inside a <form> (a row's
   remove, a "hear it" play) submitted it (Routines' editor on wf/160).
   It is ``type="button"`` unless the caller says otherwise.
2. NEWS-04/08 (F-029): a valid news feed's dot was grey. news.jsx draws
   it with tone "live", which StatusDot didn't know; it is the brand
   colour now, as Pill draws "live".
3. POD-07: subscribing to an address that answers with a web page stored
   an untitled row that every poll passed over in silence (failed: 0, no
   error). The subscribe reads the feed first and refuses what isn't one
   (422, plain words, nothing stored); the poll calls such a page "not a
   podcast feed". A feed that can't be reached now still subscribes.
4. CAL-06 (F-030): an event could end before it starts. 422 with plain
   words, on create and on edit; the web form already says it.

DB-free: auth faked; the database is a marker that raises.
"""

from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import web.backend.api.podcasts as podcasts_api
from domovoi import admin_auth, egress
from domovoi.tests.auth_testkit import HEADER, install_fake_db
from domovoi.workers import podcast_feed_poller as poller
from web.backend.api import calendar as calendar_api
from web.backend.main import app

REPO = Path(__file__).resolve().parents[2]
COMPONENTS = (REPO / "web" / "static" / "components.jsx").read_text(encoding="utf-8")
DEVICE_TOKEN = "d3v1ce-t0ken"


# ─── 1. IconButton never submits a form ──────────────────────────────────


def test_icon_button_is_a_plain_button_unless_told_otherwise() -> None:
    m = re.search(r"const IconButton = \(\{([^}]*)\}\) => \(\s*<button([^>]*)>", COMPONENTS)
    assert m, "IconButton's definition moved"
    params, attrs = m.group(1), m.group(2)
    assert "type = 'button'" in params              # the default
    assert attrs.strip().startswith("type={type}")  # and it reaches the element
    assert attrs.index("type={type}") < attrs.index("{...rest}")


def test_no_form_holds_an_untyped_button() -> None:
    """Every <button>, <Button> and <IconButton> written inside a <form>
    says what it is (IconButton is typed by default, so it may omit it)."""
    bad = []
    for p in sorted((REPO / "web" / "static").glob("*.jsx")):
        s = p.read_text(encoding="utf-8")
        for f in re.finditer(r"<form\b", s):
            block = s[f.start():s.find("</form>", f.start())]
            for b in re.finditer(r"<(button|Button)\b[^>]*?>", block, re.S):
                if "type=" not in b.group(0):
                    bad.append(f"{p.name}:{s.count(chr(10), 0, f.start() + b.start()) + 1}")
    assert not bad, bad


# ─── 2. A live dot is the brand colour ───────────────────────────────────


def test_status_dot_draws_live_in_the_brand_colour() -> None:
    m = re.search(r"const StatusDot = .*?\n\};", COMPONENTS, re.S)
    assert m
    dot = m.group(0)
    assert "live: 'var(--brand)'" in dot and "live:  'var(--brand-halo)'" in dot
    news = (REPO / "web" / "static" / "news.jsx").read_text(encoding="utf-8")
    assert "feed.valid ? 'live' : 'idle'" in news


# ─── 3. POD-07: a page that isn't a feed ─────────────────────────────────

HTML = (b"<!doctype html><html><head><title>My show</title></head>"
        b"<body><p>Listen on our site!</p></body></html>")
EMPTY_RSS = (b'<?xml version="1.0"?><rss version="2.0"><channel>'
             b"<title>New show</title></channel></rss>")
RSS = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>Show</title>'
       b'<item><title>Ep 1</title><enclosure url="https://feeds.example.com/1.mp3" '
       b'type="audio/mpeg" length="1"/></item></channel></rss>')


def _serve(monkeypatch, body: bytes) -> None:
    pytest.importorskip("feedparser")
    monkeypatch.setattr(poller, "fetch_feed", lambda url, **_: poller.FeedDocument(content=body))


def test_a_web_page_is_not_a_feed(monkeypatch) -> None:
    _serve(monkeypatch, HTML)
    with pytest.raises(poller.FeedUnreadable) as e:
        poller._parse_feed_blocking("https://feeds.example.com/show")
    assert e.value.reason == "not_a_feed"
    assert poller.FAILURE_WORDS["not_a_feed"] == "not a podcast feed"


@pytest.mark.parametrize("body", [EMPTY_RSS, RSS], ids=["no episodes yet", "episodes"])
def test_a_real_feed_reads_even_with_no_episodes_yet(monkeypatch, body) -> None:
    _serve(monkeypatch, body)
    parsed = poller._parse_feed_blocking("https://feeds.example.com/show.xml")
    assert parsed.version.startswith("rss")


@pytest.fixture
def subscribe(monkeypatch):
    """POST a subscription with the feed check on and the internet allowed.
    Returns (call, stored): ``stored`` is set when the row would be written."""
    install_fake_db(monkeypatch, admin=True, device_token=DEVICE_TOKEN)
    admin_auth.URL_FETCH_LIMITER.reset()  # the precheck is paced (R8-MAIN151-5)
    monkeypatch.setattr(podcasts_api, "FEED_PRECHECK", True)
    monkeypatch.setattr(egress, "internet_turned_off", lambda: False)
    stored: list[bool] = []

    class Stored(BaseException):
        pass

    @asynccontextmanager
    async def _db():
        stored.append(True)
        raise Stored()
        yield  # pragma: no cover

    monkeypatch.setattr(podcasts_api, "session_scope", _db)

    def call():
        c = TestClient(app, headers={"X-Requested-With": "domovoi-tests", HEADER: DEVICE_TOKEN})
        try:
            return c.post("/api/podcasts/subscriptions",
                          json={"feed_url": "https://feeds.example.com/show"})
        except Stored:
            return None

    return call, stored


def test_subscribing_to_a_web_page_is_refused_in_plain_words(subscribe, monkeypatch) -> None:
    call, stored = subscribe
    _serve(monkeypatch, HTML)
    r = call()
    assert r is not None and r.status_code == 422
    assert r.json()["detail"] == podcasts_api.NOT_A_FEED
    assert "isn't a podcast feed" in r.json()["detail"]
    assert stored == []                                       # no dead row


def test_a_real_feed_is_subscribed(subscribe, monkeypatch) -> None:
    call, stored = subscribe
    _serve(monkeypatch, RSS)
    assert call() is None and stored == [True]


def test_a_feed_that_cant_be_reached_now_still_subscribes(subscribe, monkeypatch) -> None:
    call, stored = subscribe

    def down(url, **_):
        raise OSError("no route to host")

    monkeypatch.setattr(poller, "fetch_feed", down)
    assert call() is None and stored == [True]


def test_a_slow_feed_never_holds_the_subscribe_up(monkeypatch) -> None:
    monkeypatch.setattr(podcasts_api, "FEED_PRECHECK", True)
    monkeypatch.setattr(podcasts_api, "FEED_PRECHECK_SEC", 0.05)
    monkeypatch.setattr(egress, "internet_turned_off", lambda: False)
    import time as _time

    monkeypatch.setattr(poller, "_parse_feed_blocking", lambda url, **_: _time.sleep(0.5))
    asyncio.run(podcasts_api._refuse_what_is_not_a_feed("https://feeds.example.com/show"))


def test_with_the_internet_off_nothing_is_read(monkeypatch) -> None:
    monkeypatch.setattr(podcasts_api, "FEED_PRECHECK", True)
    monkeypatch.setattr(egress, "internet_turned_off", lambda: True)

    def never(url):
        raise AssertionError("fetched with the internet off")

    monkeypatch.setattr(poller, "_parse_feed_blocking", lambda url, **_: never(url))
    asyncio.run(podcasts_api._refuse_what_is_not_a_feed("https://feeds.example.com/show"))


# ─── 4. CAL-06: an event can't end before it starts ──────────────────────

T0 = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(("start", "end", "refused"), [
    (T0, T0.replace(hour=14), True),
    (T0, T0, False),                                 # a moment is allowed
    (T0, T0.replace(hour=16), False),
    (T0, None, False),
    (T0.replace(tzinfo=None), T0.replace(hour=14), True),  # naive read as UTC
])
def test_an_end_before_the_start_is_refused(start, end, refused) -> None:
    if refused:
        with pytest.raises(HTTPException) as e:
            calendar_api._refuse_end_before_start(start, end)
        assert e.value.status_code == 422 and e.value.detail == calendar_api.END_BEFORE_START
    else:
        calendar_api._refuse_end_before_start(start, end)


def test_the_create_route_answers_422_before_anything_is_stored(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, device_token=DEVICE_TOKEN)

    @asynccontextmanager
    async def _db():
        raise AssertionError("reached the database")
        yield  # pragma: no cover

    monkeypatch.setattr(calendar_api, "session_scope", _db)
    c = TestClient(app, headers={"X-Requested-With": "domovoi-tests", HEADER: DEVICE_TOKEN})
    r = c.post("/api/calendar/events", json={"title": "Dentist", "starts_at": "2026-12-04T15:00:00Z",
                                              "ends_at": "2026-12-04T14:00:00Z"})
    assert r.status_code == 422 and r.json()["detail"] == calendar_api.END_BEFORE_START


def test_the_edit_route_checks_against_the_stored_end() -> None:
    src = (REPO / "web" / "backend" / "api" / "calendar.py").read_text(encoding="utf-8")
    patch = src[src.index("async def patch_event"):src.index("async def delete_event")]
    assert "_refuse_end_before_start(" in patch and "SELECT starts_at, ends_at" in patch


def test_the_web_form_says_it_too() -> None:
    cal = (REPO / "web" / "static" / "calendar.jsx").read_text(encoding="utf-8")
    assert "new Date(d.ends_at) <= new Date(d.starts_at)) e.ends_at = 'end must be after start'" in cal
