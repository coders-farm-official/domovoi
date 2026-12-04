"""The guest Wi-Fi card (1.6.0, plan item 7): domovoi/guest_wifi.py,
domovoi/secret_box.py, the core and web routes, the voice handler
(domovoi/handlers/guest_wifi.py), the printed card and the room screen.

The rules under test: the password is sealed at rest, never spoken, never
in a reply or a log, never in an open read; the QR text follows the WIFI:
format with its escaping; voice offers only what works here.
"""

from __future__ import annotations

import logging

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from domovoi import admin_auth, guest_wifi, secret_box
from domovoi.models import Context, Intent
from domovoi.tests.auth_testkit import bearer, install_fake_db
from domovoi.tests.conftest import fast_path_winner, requires_db

PW = "Tr0ub4dor;&3:x"


@pytest.fixture(autouse=True)
def _key_dir(tmp_path, monkeypatch):
    """The secret key file goes in this test's own config dir."""
    monkeypatch.setattr(admin_auth, "CONFIG_DIR", tmp_path / "cfg")
    guest_wifi._ROOMS.clear()
    yield
    guest_wifi._ROOMS.clear()


# ─── the WIFI: text ──────────────────────────────────────────────────────


@pytest.mark.parametrize(("ssid", "pw", "sec", "hidden", "want"), [
    ("Guests", "hunter2hunter", "WPA2", False, "WIFI:T:WPA;S:Guests;P:hunter2hunter;;"),
    ("Guests", "x" * 8, "WPA3", True, "WIFI:T:WPA;S:Guests;P:xxxxxxxx;H:true;;"),
    ("Coffee shop", None, "nopass", False, "WIFI:T:nopass;S:Coffee shop;;"),
    ('a;b,c:d"e\\f', 'p;w,d:"\\', "WPA", False, 'WIFI:T:WPA;S:a\\;b\\,c\\:d\\"e\\\\f;P:p\\;w\\,d\\:\\"\\\\;;'),
    # A value that reads as hex is quoted, so a scanner doesn't take it as bytes.
    ("CAFE", "DEADBEEF", "WPA2", False, 'WIFI:T:WPA;S:"CAFE";P:"DEADBEEF";;'),
    ("ABC", "abcdefabc", "WPA2", False, "WIFI:T:WPA;S:ABC;P:abcdefabc;;"),
])
def test_payload(ssid, pw, sec, hidden, want):
    assert guest_wifi.payload(ssid, pw, sec, hidden) == want


def test_qr_rows_are_a_square_of_modules():
    rows = guest_wifi.qr_rows(guest_wifi.payload("Guests", "hunter2hunter", "WPA2"))
    assert len(rows) >= 21 and all(len(r) == len(rows) and set(r) <= {"#", "."} for r in rows)
    # The finder pattern in the top-left corner.
    assert rows[0][:7] == "#######"


@pytest.mark.parametrize(("ssid", "sec", "pw", "msg"), [
    ("", "WPA2", "hunter2hunter", "name"),
    ("x" * 33, "WPA2", "hunter2hunter", "32"),
    ("ok", "WEP", "hunter2hunter", "security"),
    ("ok", "WPA2", "short", "8 to 63"),
    ("ok", "WPA2", "x" * 64, "8 to 63"),
    ("ok", "WPA2", "bad\nline1", "character"),
    ("bad\tname", "WPA2", "hunter2hunter", "character"),
])
def test_check_refuses(ssid, sec, pw, msg):
    with pytest.raises(guest_wifi.Invalid, match=msg):
        guest_wifi.check(ssid, sec, pw, have_password=False)


def test_check_keeps_or_drops_the_password():
    assert guest_wifi.check(" Guests ", "WPA2", None, have_password=True) == ("Guests", "WPA2", None)
    assert guest_wifi.check("Guests", "nopass", "ignored!", have_password=False) == ("Guests", "nopass", None)
    with pytest.raises(guest_wifi.Invalid):
        guest_wifi.check("Guests", "WPA2", None, have_password=False)


# ─── sealed at rest ──────────────────────────────────────────────────────


def test_secret_box_round_trip_purpose_and_key(tmp_path):
    blob = secret_box.seal(PW, "guest_wifi.password")
    assert PW.encode() not in blob
    assert secret_box.open_sealed(blob, "guest_wifi.password") == PW
    assert secret_box.seal(PW, "guest_wifi.password") != blob          # a fresh nonce each time
    with pytest.raises(secret_box.SecretBoxError):
        secret_box.open_sealed(blob, "something.else")
    key = secret_box.key_path()
    assert key.read_bytes() and len(key.read_bytes()) == 32
    key.unlink()
    with pytest.raises(secret_box.SecretBoxError, match="missing"):
        secret_box.open_sealed(blob, "guest_wifi.password")


# ─── the printed card ────────────────────────────────────────────────────


def test_the_printed_card_is_one_page_with_the_words(tmp_path):
    pytest.importorskip("reportlab")
    from domovoi.printing import templates

    out = tmp_path / "card.pdf"
    templates.wifi_card(out, ssid="Guests", password="hunter2hunter", security_label="WPA2",
                        qr=guest_wifi.qr_rows("WIFI:T:WPA;S:Guests;P:hunter2hunter;;"), paper=(612, 792))
    data = out.read_bytes()
    assert data.startswith(b"%PDF") and data.count(b"/Type /Page\n") + data.count(b"/Type /Page>>") <= 2
    pdfium = pytest.importorskip("pypdfium2")
    doc = pdfium.PdfDocument(str(out))
    try:
        assert len(doc) == 1
        words = doc[0].get_textpage().get_text_range()
    finally:
        doc.close()
    for w in ("Guest Wi-Fi", "Guests", "hunter2hunter"):
        assert w in words


# ─── voice: what it owns ─────────────────────────────────────────────────


OURS = [
    "what's the wifi password", "what is the wi-fi password", "what's the guest wifi password",
    "tell me the wifi password", "can i have the wifi password", "wifi password",
    "what's the password for the wifi", "how can my guests join the wifi", "how do guests get on the wifi",
    "what's the guest network", "print the wifi card", "print the guest wifi password",
    "show me the wifi password", "show the guest wifi card on the screen",
    # Getting on the wifi is the offer, not the manual (INT-27).
    "how do i connect to the wifi", "how do i get on the guest wifi", "how do i join the wifi",
    "hey domovoi, how can we get on the wifi",
]
NOT_OURS = {
    "how's the wifi": "wifi",
    "fix the wifi": "wifi",
    "what's the admin password": "house_facts",
    "print my cover letter": "printing",
    # "How do I …" is otherwise the help desk's (band 106), Domovoi's own manual.
    "how do i set up the guest wifi": "help_desk",
    "how do i change the guest wifi password": "help_desk",
}


@pytest.mark.parametrize("phrase", OURS)
def test_guest_wifi_owns_its_phrases(phrase):
    assert fast_path_winner(phrase) == "guest_wifi"


@pytest.mark.parametrize(("phrase", "owner"), sorted(NOT_OURS.items()))
def test_guest_wifi_does_not_poach(phrase, owner):
    assert fast_path_winner(phrase) == owner


def test_the_house_facts_trust_answers_leave_wifi_alone():
    from domovoi import house_facts as hf

    assert hf.secret_asked(hf.normalize("what's the wifi password")) is None


# ─── the room screen ─────────────────────────────────────────────────────


def test_a_room_shows_the_card_for_two_minutes():
    t = [100.0]
    clock = lambda: t[0]  # noqa: E731
    guest_wifi.show_in_room(None, "kitchen", clock=clock)
    assert guest_wifi.shown_in_room("kitchen", clock=clock) == pytest.approx(guest_wifi.ROOM_SHOW_SEC)
    t[0] += guest_wifi.ROOM_SHOW_SEC + 1
    assert guest_wifi.shown_in_room("kitchen", clock=clock) is None
    assert guest_wifi.shown_in_room("hall") is None


def test_the_room_display_frame_carries_the_card_only_while_shown(monkeypatch):
    from domovoi import room_display

    a = {"type": "room_display", "sent_at_ms": 0, "now_playing": None, "timers": [], "ringing": None,
         "media": None, "guest_wifi": None}
    b = dict(a, guest_wifi={"ssid": "Guests", "password": "hunter2hunter", "qr_text": "WIFI:..."})
    assert room_display.differs(a, b) and room_display.differs(b, a)
    assert not room_display.differs(b, dict(b))


# ─── routes: who may ─────────────────────────────────────────────────────


def _core() -> AsyncClient:
    from domovoi.main import app as core_app

    return AsyncClient(transport=ASGITransport(app=core_app, raise_app_exceptions=False), base_url="http://test")


def _web() -> AsyncClient:
    from web.backend.main import app as web_app

    return AsyncClient(transport=ASGITransport(app=web_app, raise_app_exceptions=False),
                       base_url="http://test", headers={"X-Requested-With": "domovoi-tests"})


FAKE_CARD = {"ssid": "Guests", "security": "WPA2", "security_label": "WPA2", "hidden": False,
             "password": "hunter2hunter", "broken": False, "qr_text": "WIFI:T:WPA;S:Guests;P:hunter2hunter;;",
             "qr": ["#"], "updated_at": None}


@pytest.fixture
def fake_card(monkeypatch):
    async def card():
        return dict(FAKE_CARD)

    monkeypatch.setattr(guest_wifi, "card", card)


@pytest.mark.asyncio
async def test_core_card_needs_the_household_after_setup(monkeypatch, fake_card):
    install_fake_db(monkeypatch, admin=True, sessions={"adm"}, device_token="tok")
    async with _core() as c:
        assert (await c.get("/v1/guest-wifi")).status_code == 401
        # The dashboard cookie alone and ?device_token= are not enough for the password.
        assert (await c.get("/v1/guest-wifi", params={"device_token": "tok"})).status_code == 401
        ok = await c.get("/v1/guest-wifi", headers={"X-Device-Token": "tok"})
        assert ok.status_code == 200 and ok.json()["card"]["password"] == "hunter2hunter"
        assert (await c.get("/v1/guest-wifi", headers=bearer("adm"))).status_code == 200
        # Setting it is the admin's: the household token isn't enough.
        put = await c.put("/v1/guest-wifi", json={"ssid": "x", "security": "nopass"},
                          headers={"X-Device-Token": "tok"})
        assert put.status_code == 401
        assert (await c.delete("/v1/guest-wifi", headers={"X-Device-Token": "tok"})).status_code == 401
        assert (await c.post("/v1/guest-wifi/screens", json={"label": "hall"},
                             headers={"X-Device-Token": "tok"})).status_code == 401
        # A screen with no key, or a made-up one: refused.
        assert (await c.get("/v1/guest-wifi/screen")).status_code == 403
        bad = await c.get("/v1/guest-wifi/screen", headers={"X-Guest-Wifi-Screen": "x" * 43})
        assert bad.status_code in (403, 500)


@pytest.mark.asyncio
async def test_web_card_routes_wear_the_same_tiers(monkeypatch):
    install_fake_db(monkeypatch, admin=True, sessions={"adm"}, device_token="tok")
    async with _web() as c:
        assert (await c.get("/api/guest-wifi")).status_code == 401
        assert (await c.put("/api/guest-wifi", json={"ssid": "x", "security": "nopass"},
                            headers={"X-Device-Token": "tok"})).status_code == 401
        assert (await c.get("/api/guest-wifi/screens", headers={"X-Device-Token": "tok"})).status_code == 401
        assert (await c.post("/api/guest-wifi/print", json={})).status_code == 401
        assert (await c.get("/api/satellites/kitchen/guest-wifi")).status_code == 401


# ─── with the database ───────────────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_saved_sealed_kept_and_cleared(db_session):
    await guest_wifi.clear()
    assert await guest_wifi.card() is None
    await guest_wifi.save("Guests", "WPA2", PW, False)
    raw = (await db_session.execute(text("SELECT password_sealed FROM guest_wifi"))).scalar_one()
    assert PW.encode() not in bytes(raw)
    card = await guest_wifi.card()
    assert card["password"] == PW and card["ssid"] == "Guests"
    assert card["qr_text"] == guest_wifi.payload("Guests", PW, "WPA2")
    # None keeps the password; a new name doesn't lose it.
    await guest_wifi.save("Guests 2", "WPA3", None, True)
    card = await guest_wifi.card()
    assert (card["ssid"], card["password"], card["hidden"]) == ("Guests 2", PW, True)
    # Open: no password kept at all.
    await guest_wifi.save("Open", "nopass", None)
    assert (await db_session.execute(text("SELECT password_sealed FROM guest_wifi"))).scalar_one() is None
    # A key file that went missing: the card says so, never a value.
    await guest_wifi.save("Guests", "WPA2", PW)
    secret_box.key_path().unlink()
    broken = await guest_wifi.card()
    assert broken["broken"] is True and broken["password"] is None and broken["qr"] is None
    await guest_wifi.clear()
    assert await guest_wifi.card() is None


@requires_db
@pytest.mark.asyncio
async def test_screens_are_keys_kept_as_hashes(db_session):
    await guest_wifi.clear()
    await guest_wifi.save("Guests", "WPA2", PW)
    s = await guest_wifi.add_screen("Hall tablet")
    stored = (await db_session.execute(text("SELECT key_hash FROM guest_wifi_screens"))).scalar_one()
    assert s["key"] not in stored
    assert await guest_wifi.screen_allowed(s["key"])
    assert not await guest_wifi.screen_allowed(s["key"][:-1] + ("A" if s["key"][-1] != "A" else "B"))
    assert [x["label"] for x in await guest_wifi.list_screens()] == ["Hall tablet"]
    async with _core() as c:
        ok = await c.get("/v1/guest-wifi/screen", headers={"X-Guest-Wifi-Screen": s["key"]})
        assert ok.status_code == 200 and ok.json()["card"]["password"] == PW
    assert await guest_wifi.remove_screen(s["id"])
    assert not await guest_wifi.screen_allowed(s["key"])
    await guest_wifi.clear()


@pytest.fixture
async def voice(db_session, monkeypatch):
    from domovoi.handlers.guest_wifi import GuestWifiHandler
    from domovoi.router import route

    await guest_wifi.clear()
    state = {"printer": False, "screen": False, "printed": 0}

    async def can_print(ctx):
        return state["printer"]

    def can_show(cls, ctx):
        return state["screen"] if GuestWifiHandler._room_turn(ctx) else True

    async def wifi_card(printer_id, who):
        state["printed"] += 1
        state["who"] = who
        return {"id": 1}

    monkeypatch.setattr(GuestWifiHandler, "_can_print", staticmethod(can_print))
    monkeypatch.setattr(GuestWifiHandler, "_can_show", classmethod(can_show))
    from domovoi.printing import jobs

    monkeypatch.setattr(jobs, "wifi_card", wifi_card)
    sessions: dict[str, object] = {}

    class _App:
        class state:  # noqa: N801
            pass

    async def say(utterance: str, room: str = "kitchen", *, typed: bool = False):
        ctx = Context(room_id=room, session_id=sessions.get(room), online=True, app=_App(),
                      trigger="typed" if typed else None)
        resp = await route(Intent(transcript=utterance, room_id=room), ctx, db_session)
        sessions[room] = resp.session_id
        return resp

    say.state = state
    yield say
    await guest_wifi.clear()


@requires_db
@pytest.mark.asyncio
async def test_voice_not_set_up(voice):
    r = await voice("what's the wifi password")
    assert r.matched_handler == "guest_wifi"
    assert "isn't set up yet" in r.text and "Settings" in r.text


@requires_db
@pytest.mark.asyncio
async def test_voice_never_says_it_and_offers_what_works(voice, caplog):
    caplog.set_level(logging.DEBUG)
    await guest_wifi.save("Guests", "WPA2", PW)
    # Neither a printer nor a screen in this room: where the card is.
    r = await voice("what's the wifi password")
    assert PW not in r.text and "Home page" in r.text and not r.expect_followup
    # Both: the three-way question, question last, cue on voice.
    voice.state.update(printer=True, screen=True)
    r = await voice("what's the wifi password")
    assert r.text == ("I don't give out the Wi-Fi password. Should I print the guest Wi-Fi card, "
                      "or show it on a screen? Say print, show, or no.")
    r = await voice("print it please")
    assert r.text == "Printing the guest Wi-Fi card." and voice.state["printed"] == 1
    assert voice.state["who"].room_id == "kitchen"
    r = await voice("what's the wifi password")
    r = await voice("show it")
    assert "on the screen" in r.text and guest_wifi.shown_in_room("kitchen")
    r = await voice("what's the wifi password")
    r = await voice("no")
    assert r.text == "OK." and voice.state["printed"] == 1
    # Printer only: a yes/no.
    voice.state.update(screen=False)
    r = await voice("what's the guest wifi password")
    assert r.text.endswith("Should I print the guest Wi-Fi card? Say yes or no.")
    r = await voice("yes")
    assert voice.state["printed"] == 2
    assert PW not in caplog.text


@requires_db
@pytest.mark.asyncio
async def test_typed_chat_asks_the_same_without_the_spoken_cue(voice):
    await guest_wifi.save("Guests", "WPA2", PW)
    voice.state.update(printer=True)
    r = await voice("What's the Wi-Fi password?", room="typed-room", typed=True)
    assert r.text == ("I don't give out the Wi-Fi password. Should I print the guest Wi-Fi card, "
                      "or show it on a screen?")
    r = await voice("show", room="typed-room", typed=True)
    assert "Home page" in r.text and PW not in r.text


@pytest.mark.asyncio
async def test_the_frame_part_matches_the_fixture_the_apps_read(fake_card):
    import json
    from pathlib import Path

    frames = json.loads((Path(__file__).resolve().parents[2] / "docs" / "uml" / "satellite-fixtures.json")
                        .read_text(encoding="utf-8"))["room_display_frames"]
    assert await guest_wifi.frame_part("kitchen") is None
    guest_wifi.show_in_room(None, "kitchen")
    part = await guest_wifi.frame_part("kitchen")
    assert list(part) == frames["guest_wifi_keys"] == list(frames["guest_wifi_sample"])
    assert part["password"] == "hunter2hunter"
