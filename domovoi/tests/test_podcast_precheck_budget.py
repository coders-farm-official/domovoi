"""The podcast subscribe's feed check has a budget (R8-MAIN151-5).

``asyncio.wait_for`` stopped the WAIT after 6 s, not the thread: the fetch
ran on for up to 120 s (30 s per read, four reads' deadline) in the web
process's shared pool, and nothing limited how many ran. Now the fetch
itself gets the 6-second budget, at most ``FEED_PRECHECK_SLOTS`` checks run
at once (one more is a plain 503 "busy"), and a caller who isn't an admin
is paced by ``check_outbound_fetch`` like every other caller-chosen fetch.

DB-free: auth faked; the database is a marker that raises.
"""

from __future__ import annotations

import asyncio
import threading
import time
from contextlib import asynccontextmanager

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import web.backend.api.podcasts as podcasts_api
from domovoi import admin_auth, egress, net_safety
from domovoi.tests.auth_testkit import HEADER, install_fake_db
from domovoi.workers import podcast_feed_poller as poller
from web.backend.main import app

DEVICE_TOKEN = "d3v1ce-t0ken"
FEED = "https://feeds.example.com/show"
RSS = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>Show</title>'
       b'<item><title>Ep 1</title></item></channel></rss>')


@pytest.fixture(autouse=True)
def _checks_on(monkeypatch):
    monkeypatch.setattr(podcasts_api, "FEED_PRECHECK", True)
    monkeypatch.setattr(egress, "internet_turned_off", lambda: False)


def test_the_fetch_itself_gets_the_six_second_budget(monkeypatch) -> None:
    pytest.importorskip("feedparser")
    seen: list[float] = []

    def fetch(url, *, timeout, **_):
        seen.append(timeout)
        return net_safety.FetchResult(url=url, status_code=200, content=RSS)

    monkeypatch.setattr(poller.net_safety, "fetch_bytes_sync", fetch)
    asyncio.run(podcasts_api._refuse_what_is_not_a_feed(FEED))
    (timeout,) = seen
    # The whole fetch (its deadline is this many reads) fits the wait.
    assert timeout * net_safety.FETCH_DEADLINE_TIMEOUTS <= podcasts_api.FEED_PRECHECK_SEC
    assert timeout < 30.0


def test_the_poller_keeps_its_own_longer_timeout(monkeypatch) -> None:
    seen: list[float] = []

    def fetch(url, *, timeout, **_):
        seen.append(timeout)
        return net_safety.FetchResult(url=url, status_code=200, content=RSS)

    monkeypatch.setattr(poller.net_safety, "fetch_bytes_sync", fetch)
    poller.fetch_feed(FEED, conditional=False)
    assert seen == [30.0]


def test_at_most_a_few_checks_run_at_once(monkeypatch) -> None:
    release = threading.Event()
    running: list[int] = []
    peak = [0]
    lock = threading.Lock()

    def slow(url, **_):
        with lock:
            running.append(1)
            peak[0] = max(peak[0], len(running))
        try:
            release.wait(10)
        finally:
            with lock:
                running.pop()

    monkeypatch.setattr(poller, "_parse_feed_blocking", slow)
    monkeypatch.setattr(podcasts_api, "FEED_PRECHECK_SEC", 0.05)
    slots = podcasts_api.FEED_PRECHECK_SLOTS
    assert 2 <= slots <= 4

    async def run() -> list[object]:
        out: list[object] = []
        for _ in range(slots):
            # Each gives up waiting at once; its thread holds the slot on.
            out.append(await podcasts_api._refuse_what_is_not_a_feed(FEED))
        try:
            with pytest.raises(HTTPException) as e:
                await podcasts_api._refuse_what_is_not_a_feed(FEED)
            out.append(e.value)
            with lock:
                peak.append(len(running))           # still all running now
        finally:
            release.set()                           # before the pool shuts down
        return out

    try:
        *_, busy = asyncio.run(run())
        assert busy.status_code == 503
        assert busy.detail == podcasts_api.FEED_CHECK_BUSY and "Try again" in busy.detail
        assert peak[0] == slots
        assert peak[1] == slots                     # the refused one ran nothing
    finally:
        release.set()
    # The slots come back when the threads end, not when the waits did.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if podcasts_api._PRECHECK_SLOTS.acquire(blocking=False):
            podcasts_api._PRECHECK_SLOTS.release()
            if not running:
                break
        time.sleep(0.01)
    assert not running
    got = [podcasts_api._PRECHECK_SLOTS.acquire(blocking=False) for _ in range(slots)]
    for ok in got:
        if ok:
            podcasts_api._PRECHECK_SLOTS.release()
    assert all(got)


@pytest.fixture
def subscribe(monkeypatch):
    install_fake_db(monkeypatch, admin=True, device_token=DEVICE_TOKEN)
    admin_auth.URL_FETCH_LIMITER.reset()
    monkeypatch.setattr(admin_auth.URL_FETCH_LIMITER, "max_per_window", 2)
    checks: list[str] = []
    monkeypatch.setattr(poller, "_parse_feed_blocking", lambda url, **_: checks.append(url))

    class Stored(BaseException):
        pass

    @asynccontextmanager
    async def _db():
        raise Stored()
        yield  # pragma: no cover

    monkeypatch.setattr(podcasts_api, "session_scope", _db)

    def call():
        c = TestClient(app, headers={"X-Requested-With": "domovoi-tests", HEADER: DEVICE_TOKEN})
        try:
            return c.post("/api/podcasts/subscriptions", json={"feed_url": FEED})
        except Stored:
            return None

    yield call, checks
    admin_auth.URL_FETCH_LIMITER.reset()


def test_a_household_caller_is_paced_like_other_fetches(subscribe) -> None:
    call, checks = subscribe
    assert call() is None and call() is None      # checked, then stored
    r = call()
    assert r is not None and r.status_code == 429
    assert "Try again" in r.json()["detail"]
    assert len(checks) == 2                          # the third never fetched
