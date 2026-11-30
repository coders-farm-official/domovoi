"""The Wi-Fi setup portal — form handling and the captive-portal routes.

Driven against a REAL http.server bound to loopback on an ephemeral port,
so the routing, the redirects and the form round-trip are exercised the way
a phone would exercise them. No radio, no root, no nmcli: the AP calls go
through an injected ``run``.
"""

from __future__ import annotations

import json
import logging
import subprocess
import threading
import types
import urllib.error
import urllib.parse
import urllib.request

import pytest

from satellite import portal_pages
from satellite import portal_transport as pt
from satellite import provisioning_protocol as proto

NONCE = "a1b2c3d4e5f60718"
PSK = "correct-horse-battery"

SCAN_STDOUT = "HomeNet:71\nHomeNet:44\nNeighbour:31\n:55\n"


# p2p-dev-wlan0 is listed FIRST on purpose: it's a virtual companion that
# cannot host an AP, and nmcli will happily pick it if nobody says otherwise.
DEVICE_STATUS = "lo:loopback\np2p-dev-wlan0:wifi-p2p\nwlan0:wifi\n"
ACTIVE_CONNECTIONS = "lo\ndomovoi-setup\n"


def _fake_run(calls, *, fail_on=None, active=ACTIVE_CONNECTIONS):
    """``fail_on`` is a substring; any command containing it returns rc=1."""
    def run(cmd, **kw):
        calls.append(list(cmd))
        joined = " ".join(cmd)
        if fail_on and fail_on in joined:
            return subprocess.CompletedProcess(
                cmd, 1, stdout="", stderr="Error: nmcli said no.")
        if "--active" in joined:
            stdout = active
        elif "wifi list" in joined:
            stdout = SCAN_STDOUT
        elif "device status" in joined:
            stdout = DEVICE_STATUS
        else:
            stdout = ""
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
    return run


class _QuickServer(pt.ThreadingHTTPServer):
    """The portal's server without the name lookup: http.server names
    itself with socket.getfqdn(bind address), a reverse DNS lookup that is
    instant for 127.0.0.1 and takes seconds for 127.0.0.2 on some hosts."""

    def server_bind(self) -> None:
        import socketserver

        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


@pytest.fixture
def portal(monkeypatch, tmp_path):
    """A portal serving on loopback, with the radio faked out. state_dir is
    redirected so the approval-code sidecar never touches a real home."""
    calls: list[list[str]] = []
    monkeypatch.setattr(pt.shutil, "which", lambda name: f"/usr/bin/{name}")
    transport = pt.PortalTransport(
        ap_ssid="Domovoi-Setup-A4F2",
        ap_psk="unit-test-key",
        device_profile="xvf3800_usb",
        profiles=["xvf3800_usb", "respeaker_2mic_hat"],
        # 127.0.0.2, not .1: the portal answers only a client on its own /24
        # that is not the portal's address itself (R7-SATROOT-1), and a
        # connection to 127.0.0.2 comes from 127.0.0.1, like a phone's.
        ip="127.0.0.2",
        bind_host="127.0.0.2",       # the real default is 0.0.0.0
        port=0,                      # ephemeral — never needs root
        state_dir=tmp_path / "domovoi-state",
        run=_fake_run(calls),
        server_factory=_QuickServer,
    )
    info = proto.build_device_info(
        nonce=NONCE,
        mac="b8:27:eb:aa:bb:cc",
        board="raspberry_pi_zero_2_w",
        model="Raspberry Pi Zero 2 W",
        profiles_supported=["xvf3800_usb"],
    )
    transport.expose(info)
    transport.calls = calls
    yield transport
    transport.withdraw()


def _url(transport, path):
    host, port = transport._server.server_address[:2]
    return f"http://{host}:{port}{path}"


def _get(transport, path, redirects=True):
    opener = urllib.request.build_opener()
    if not redirects:
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **kw):
                return None
        opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(_url(transport, path), timeout=5) as r:
            return r.status, r.read().decode("utf-8"), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8"), e.headers


def _post(transport, path, fields):
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(_url(transport, path), data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


# ─── room slug ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("raw,expected", [
    ("Kitchen", "kitchen"),
    ("Living Room", "living-room"),
    ("  Back   Porch  ", "back-porch"),
    ("Kids' Room!", "kids-room"),
    ("den---2", "den-2"),
    ("--Attic--", "attic"),
    ("Bedroom #1", "bedroom-1"),
])
def test_slugify_room(raw, expected):
    assert proto.slugify_room(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "!!!", "???", "-", "x" * 40])
def test_slugify_room_rejects(raw):
    with pytest.raises(proto.ProvisionInvalid):
        proto.slugify_room(raw)


# ─── form → payload ───────────────────────────────────────────────────────


def test_build_payload_happy_path(portal):
    payload = portal.build_payload({
        "ssid": "HomeNet", "psk": PSK, "room": "kitchen",
    })
    assert payload["room_id"] == "kitchen"
    assert payload["device_profile"] == "xvf3800_usb"
    assert payload["wifi"]["ssid"] == "HomeNet"
    assert payload["pairing_token"]                       # self-generated
    # Blank address means "discover at first start", not empty string —
    # validate_provision requires a non-empty value.
    assert payload["domovoi_url"] == proto.AUTO_DISCOVER_URL


def test_custom_room_overrides_picker_and_is_slugged(portal):
    payload = portal.build_payload({
        "ssid": "HomeNet", "psk": PSK,
        "room": "kitchen", "room_custom": "Back Porch",
    })
    assert payload["room_id"] == "back-porch"


def test_explicit_url_is_kept(portal):
    payload = portal.build_payload({
        "ssid": "HomeNet", "psk": PSK, "room": "office",
        "url": "ws://192.168.1.20:6370",
    })
    assert payload["domovoi_url"] == "ws://192.168.1.20:6370"


@pytest.mark.parametrize("fields,fragment", [
    ({"psk": PSK, "room": "kitchen"}, "network"),
    # A blank password is an open network now; a password WPA can't carry
    # is still refused before the hotspot goes.
    ({"ssid": "HomeNet", "psk": "short", "room": "kitchen"}, "password"),
    ({"ssid": "HomeNet", "psk": PSK, "room": ""}, "room"),
    ({"ssid": "HomeNet", "psk": PSK, "room": "kitchen",
      "profile": "nonexistent"}, "microphone"),
])
def test_build_payload_rejections(portal, fields, fragment):
    with pytest.raises(proto.ProvisionInvalid) as e:
        portal.build_payload(fields)
    assert fragment in str(e.value).lower()


def test_payload_validates_against_the_session_nonce(portal):
    payload = portal.build_payload({
        "ssid": "HomeNet", "psk": PSK, "room": "kitchen",
    })
    # build_payload already ran validate_provision; prove the nonce binds by
    # rejecting the same document against a different session.
    doc = proto.build_provision(
        nonce="0000000000000000", room_id="kitchen",
        domovoi_url=proto.AUTO_DISCOVER_URL, sat_type="voice",
        device_profile="xvf3800_usb", pairing_token=payload["pairing_token"],
        wifi_ssid="HomeNet", wifi_psk=PSK,
    )
    with pytest.raises(proto.ProvisionInvalid):
        proto.validate_provision(doc, portal.nonce)


# ─── captive-portal routing ───────────────────────────────────────────────


@pytest.mark.parametrize("path", pt.PROBE_PATHS)
def test_probe_urls_redirect_to_the_portal(portal, path):
    """Failing each OS's connectivity check is what makes the sign-in sheet
    open on its own."""
    status, _body, headers = _get(portal, path, redirects=False)
    assert status == 302
    assert headers["Location"] == f"http://{portal.ip}/"


def test_unknown_paths_also_redirect(portal):
    status, _body, headers = _get(portal, "/anything/at/all", redirects=False)
    assert status == 302
    assert headers["Location"] == f"http://{portal.ip}/"


def test_root_serves_the_form_with_scanned_networks(portal):
    status, body, _h = _get(portal, "/")
    assert status == 200
    assert "<form" in body and 'action="/provision"' in body
    # Strongest-first, deduplicated, hidden (empty SSID) dropped.
    assert body.index("HomeNet") < body.index("Neighbour")
    # One <option> per SSID (the name appears twice inside it — value + text).
    assert body.count('<option value="HomeNet"') == 1


def test_form_needs_no_javascript(portal):
    _s, body, _h = _get(portal, "/")
    assert "<script" not in body.lower()


def test_device_info_endpoint_matches_the_gadget_document(portal):
    status, body, _h = _get(portal, "/device-info")
    assert status == 200
    assert proto.validate_device_info(json.loads(body))["nonce"] == NONCE


# ─── the submit round-trip ────────────────────────────────────────────────


def test_submit_answers_the_phone_then_hands_over(portal):
    """The response must reach the phone before the AP drops — accepting the
    credentials tears down the network it is reading over."""
    status, body = _post(portal, "/provision", {
        "ssid": "HomeNet", "psk": PSK, "room": "kitchen",
    })
    assert status == 200
    assert portal.approval_code in body          # for the dashboard approval
    assert "kitchen" in body
    assert PSK not in body

    payload = portal.wait_for_provision(NONCE)   # already queued
    assert payload["room_id"] == "kitchen"
    assert payload["wifi"]["psk"] == PSK


def test_the_session_code_is_six_digits(portal):
    """The code the customer reads off the portal is the one the core
    compares, so it is a credential: six digits, zero-padded."""
    assert len(portal.approval_code) == 6
    assert portal.approval_code.isdigit()
    assert all(len(pt.generate_approval_code()) == 6 for _ in range(50))


def test_bad_room_redisplays_the_form_without_the_password(portal):
    status, body = _post(portal, "/provision", {
        "ssid": "HomeNet", "psk": PSK, "room": "", "room_custom": "!!!",
    })
    assert status == 400                         # refused, and says so
    assert "<form" in body
    assert PSK not in body
    assert portal._queue.empty()                 # nothing handed over


# ─── the server address and the request size ──────────────────────────────
#
# The address field is typed by whoever joined the setup network, and the
# satellite hands its pairing token to whatever it dials; the body is read
# by a server running as root.


@pytest.mark.parametrize("url", [
    "http://192.168.1.20:6370",
    "ws://8.8.8.8:6370",
    "ws://example.com:6370",
    "ws://127.0.0.1:6370",
    "ws://user:pw@192.168.1.20:6370",
])
def test_an_address_off_the_lan_is_refused_with_a_400(portal, url):
    status, body = _post(portal, "/provision", {
        "ssid": "HomeNet", "psk": PSK, "room": "kitchen", "url": url,
    })
    assert status == 400
    assert "<form" in body                       # the form comes back...
    assert "ws://" in body and "your own" in body  # ...with the rule
    assert PSK not in body
    assert portal._queue.empty()                 # nothing handed over


@pytest.mark.parametrize("url,resolved", [
    ("ws://192.168.1.20:6370", "ws://192.168.1.20:6370"),
    ("192.168.1.20", "ws://192.168.1.20:6370"),
    ("domovoi.local", "ws://domovoi.local:6370"),
])
def test_the_accepted_page_shows_the_resolved_server(portal, url, resolved):
    status, body = _post(portal, "/provision", {
        "ssid": "HomeNet", "psk": PSK, "room": "kitchen", "url": url,
    })
    assert status == 200
    assert resolved in body
    payload = portal.wait_for_provision(NONCE)
    assert payload["domovoi_url"] == resolved


def test_the_accepted_page_says_when_the_server_will_be_discovered(portal):
    status, body = _post(portal, "/provision", {
        "ssid": "HomeNet", "psk": PSK, "room": "kitchen",
    })
    assert status == 200
    assert "by itself" in body
    assert portal.wait_for_provision(NONCE)["domovoi_url"] == proto.AUTO_DISCOVER_URL


def _raw_post(transport, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
    """A hand-rolled request, so the Content-Length can lie."""
    import socket

    host, port = transport._server.server_address[:2]
    lines = ["POST /provision HTTP/1.1", f"Host: {host}:{port}",
             "Content-Type: application/x-www-form-urlencoded"]
    lines += [f"{k}: {v}" for k, v in headers.items()]
    raw = ("\r\n".join(lines) + "\r\n\r\n").encode() + (body or b"")
    with socket.create_connection((host, port), timeout=5) as s:
        s.sendall(raw)
        s.shutdown(socket.SHUT_WR)
        chunks = []
        while True:
            c = s.recv(65536)
            if not c:
                break
            chunks.append(c)
    response = b"".join(chunks)
    status = int(response.split(b" ", 2)[1])
    return status, response


def test_a_body_over_the_cap_is_refused_without_being_read(portal):
    """The Content-Length says megabytes; the server answers 413 at once,
    reads none of it and closes the connection."""
    declared = pt.MAX_POST_BYTES * 1000
    status, response = _raw_post(portal, {"Content-Length": str(declared)}, b"ssid=x")
    assert status == 413
    assert b"Connection: close" in response
    assert portal._queue.empty()


def test_a_body_at_the_cap_is_still_read(portal):
    fields = {"ssid": "HomeNet", "psk": PSK, "room": "kitchen"}
    data = urllib.parse.urlencode(fields).encode()
    padding = b"&pad=" + b"x" * (pt.MAX_POST_BYTES - len(data) - 5)
    body = data + padding
    assert len(body) == pt.MAX_POST_BYTES
    status, _ = _raw_post(portal, {"Content-Length": str(len(body))}, body)
    assert status == 200
    assert portal.wait_for_provision(NONCE)["room_id"] == "kitchen"


def test_the_cap_covers_a_credentials_form_with_room_to_spare():
    """32-byte SSID, 63-byte passphrase, a room and a server address,
    URL-encoded (every byte tripled) is well inside the cap."""
    worst = urllib.parse.urlencode({
        "ssid": "é" * 32, "psk": "é" * 63,
        "room": "", "room_custom": "é" * 32,
        "url": "wss://" + "a" * 63 + ".local:65535/",
        "profile": "respeaker_2mic_hat_v2",
    }).encode()
    assert len(worst) < pt.MAX_POST_BYTES // 2


def test_clear_provision_drops_the_payload(portal):
    portal._queue.put({"room_id": "kitchen"})
    portal.clear_provision()
    assert portal._queue.empty()


# ─── AP lifecycle ─────────────────────────────────────────────────────────


def test_the_server_listens_before_the_ap_exists(monkeypatch, tmp_path):
    """A phone probes the instant it associates. If nothing answers, the OS
    records "connected, no internet" with no sign-in offer AND caches that
    verdict against the SSID — so the prompt never appears again on that
    device. Listening first means the first probe is always answered."""
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    seen = {}
    calls = []
    base = _fake_run(calls)

    t = _transport(calls, tmp_path)

    def run(cmd, **kw):
        if "connection up" in " ".join(cmd):
            seen["server_up_when_ap_raised"] = t._server is not None
        return base(cmd, **kw)

    t.run = run
    t.expose(_info())
    try:
        assert seen["server_up_when_ap_raised"] is True
    finally:
        t.withdraw()


def test_a_failed_ap_leaves_no_socket_behind(monkeypatch, tmp_path):
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    t = _transport([], tmp_path, fail_on="connection add")
    with pytest.raises(RuntimeError):
        t.expose(_info())
    assert t._server is None


def test_expose_scans_before_raising_the_ap(portal):
    """Once the radio is hosting it can't survey the neighbourhood, so the
    scan has to come first."""
    joined = [" ".join(c) for c in portal.calls]
    scan = next(i for i, c in enumerate(joined) if "list" in c)
    create = next(i for i, c in enumerate(joined) if "connection add" in c)
    assert scan < create


def test_ap_psk_is_never_logged(portal, caplog):
    with caplog.at_level("DEBUG"):
        portal._start_ap()
    assert "unit-test-key" not in caplog.text


def test_withdraw_brings_the_ap_down_and_stops_serving(portal):
    portal.withdraw()
    assert any("down" in " ".join(c) for c in portal.calls)
    assert portal._server is None
    with pytest.raises(Exception):
        _get(portal, "/")


def test_no_server_thread_survives_withdraw(portal):
    portal.withdraw()
    assert not any(
        t.name == "domovoi-portal" and t.is_alive() for t in threading.enumerate()
    )


# ─── which transport an image boots into ──────────────────────────────────


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    from satellite import provisioning_mode as pm
    monkeypatch.setattr(pm, "CONFIG_DIR", tmp_path)
    return tmp_path


def test_baked_ap_credentials_select_the_portal(cfg, monkeypatch):
    from satellite import provisioning_mode as pm
    monkeypatch.setattr(pt.shutil, "which", lambda name: f"/usr/bin/{name}")
    (cfg / "ap.json").write_text(
        json.dumps({"ssid": "Domovoi-Setup-9C1E", "psk": "unit-test-key"})
    )
    (cfg / "image_device_profile").write_text("xvf3800_usb\n")

    transport = pm._default_transport()
    assert isinstance(transport, pt.PortalTransport)
    assert transport.ap_ssid == "Domovoi-Setup-9C1E"
    assert transport.device_profile == "xvf3800_usb"


def test_no_ap_credentials_means_the_usb_gadget(cfg):
    from satellite import provisioning_mode as pm
    assert isinstance(pm._default_transport(), pm.GadgetBackend)


@pytest.mark.parametrize("body", ['{"ssid": "x"}', "not json at all", "{}"])
def test_unusable_ap_json_falls_back_rather_than_crashing(cfg, body):
    """A half-written sidecar must not strand a device with no way to be
    adopted at all."""
    from satellite import provisioning_mode as pm
    (cfg / "ap.json").write_text(body)
    assert isinstance(pm._default_transport(), pm.GadgetBackend)


def test_device_profile_falls_back_when_unstamped(cfg):
    from satellite import provisioning_mode as pm
    assert pm.image_device_profile() == "respeaker_2mic_hat"
    (cfg / "image_device_profile").write_text("xvf3800_usb\n")
    assert pm.image_device_profile() == "xvf3800_usb"


# ─── binding and the AP address ───────────────────────────────────────────
#
# Found on hardware: the server bound PORTAL_IP explicitly and died with
# EADDRNOTAVAIL because NetworkManager's shared mode had raised the AP on
# its own 10.42.0.1 instead. The service crash-looped 27 times while the
# setup network flapped up and down.


def test_the_server_binds_every_interface_by_default():
    """A specific bind races the AP's address assignment; the socket is
    created microseconds after nmcli returns."""
    assert pt.BIND_HOST == "0.0.0.0"
    transport = pt.PortalTransport(
        ap_ssid="x", ap_psk="y", device_profile="xvf3800_usb",
    )
    assert transport.bind_host == "0.0.0.0"
    assert transport.ip == pt.PORTAL_IP        # still advertised for DNS


def test_bind_host_is_separate_from_the_advertised_address(portal):
    """The redirect URL and DNS target must stay the advertised address even
    though the socket listens more broadly."""
    status, _body, headers = _get(portal, "/generate_204", redirects=False)
    assert status == 302
    assert headers["Location"] == f"http://{portal.ip}/"


def test_the_ap_is_pinned_to_the_advertised_address(portal):
    """The captive-portal DNS drop-in is baked at prepare time and points at
    a FIXED address. If the AP comes up on NetworkManager's own subnet
    instead, every hostname resolves somewhere nothing is listening."""
    joined = [" ".join(c) for c in portal.calls]
    create = next(c for c in joined if "connection add" in c)
    assert f"ipv4.addresses {portal.ip}/24" in create
    assert "ipv4.method shared" in create


def test_the_address_is_in_the_profile_before_the_one_activation(portal):
    """The old flow raised the hotspot, modified its address, and raised it
    again: the setup network flapped and came back re-addressed. Now the
    profile carries everything and is activated exactly once."""
    joined = [" ".join(c) for c in portal.calls]
    create = next(i for i, c in enumerate(joined) if "connection add" in c)
    ups = [i for i, c in enumerate(joined) if "connection up" in c]
    assert len(ups) == 1 and create < ups[0]
    assert not any("connection modify" in c for c in joined)
    assert not any("wifi hotspot" in c for c in joined)


# ─── nmcli failures must not look like success ────────────────────────────
#
# Found on hardware: every nmcli call was fire-and-forget. `nmcli device wifi
# hotspot` failed, we set _ap_up = True regardless, bound the server on
# 0.0.0.0 (which succeeds with or without an AP), logged "setup portal up",
# and waited 21 minutes for a phone that had nothing to join. `nmcli
# connection show` listed only `lo`.


def _transport(calls, tmp_path, **kw):
    return pt.PortalTransport(
        ap_ssid="Domovoi-Setup-A4F2", ap_psk="unit-test-key",
        device_profile="xvf3800_usb", ip="127.0.0.2", bind_host="127.0.0.2",
        port=0, state_dir=tmp_path / "state", run=_fake_run(calls, **kw),
        server_factory=_QuickServer,
    )


def _info():
    return proto.build_device_info(
        nonce=NONCE, mac="b8:27:eb:aa:bb:cc", board="raspberry_pi_zero_2_w",
        model="Raspberry Pi Zero 2 W", profiles_supported=["xvf3800_usb"],
    )


def test_a_failed_hotspot_raises_instead_of_pretending(monkeypatch, tmp_path):
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    calls = []
    t = _transport(calls, tmp_path, fail_on="connection add")
    with pytest.raises(RuntimeError, match="creating the setup AP profile"):
        t.expose(_info())
    assert t._ap_up is False, "must not claim an AP that was never created"


def test_the_failure_message_carries_nmcli_stderr(monkeypatch, tmp_path):
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    t = _transport([], tmp_path, fail_on="connection add")
    with pytest.raises(RuntimeError, match="nmcli said no"):
        t.expose(_info())


def test_the_failure_message_never_leaks_the_psk(monkeypatch, tmp_path):
    """The command is in argv; it must not end up in an exception or log."""
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    t = _transport([], tmp_path, fail_on="connection add")
    try:
        t.expose(_info())
    except RuntimeError as e:
        assert "unit-test-key" not in str(e)
    else:
        pytest.fail("should have raised")


def test_the_interface_is_named_and_p2p_is_skipped(portal):
    """p2p-dev-wlan0 cannot host an AP but sits right next to wlan0 in
    nmcli's list. Letting nmcli choose is how this failed."""
    create = next(c for c in portal.calls if "connection add" in " ".join(c))
    assert "ifname" in create
    assert create[create.index("ifname") + 1] == "wlan0"


def test_no_wifi_interface_is_a_clear_error(monkeypatch, tmp_path):
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    # Don't sit through the real boot-race wait.
    monkeypatch.setattr(pt, "_IFACE_WAIT_SEC", 0.05)
    monkeypatch.setattr(pt, "_IFACE_POLL_SEC", 0.01)
    monkeypatch.setattr(pt.time, "sleep", lambda s: None)
    t = pt.PortalTransport(
        ap_ssid="x", ap_psk="y", device_profile="xvf3800_usb",
        ip="127.0.0.1", bind_host="127.0.0.1", port=0,
        state_dir=tmp_path / "state",
        run=lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, stdout="lo:loopback\n", stderr=""),
    )
    with pytest.raises(RuntimeError, match="no Wi-Fi interface"):
        t.expose(_info())


def test_an_ap_that_isnt_actually_active_is_caught(monkeypatch, tmp_path):
    """nmcli can return 0 and still leave nothing usable behind."""
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    t = _transport([], tmp_path, active="lo\n")     # AP missing from active
    with pytest.raises(RuntimeError, match="not active"):
        t.expose(_info())


def test_teardown_failures_are_logged_not_raised(monkeypatch, tmp_path, caplog):
    """Bringing the AP up must fail loudly; taking it down must not — the
    device is about to reboot anyway."""
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    calls = []
    t = _transport(calls, tmp_path)
    t.expose(_info())
    t.run = _fake_run(calls, fail_on="connection down")
    with caplog.at_level("WARNING"):
        t.withdraw()
    assert "taking the setup AP down" in caplog.text


# ─── the wireless device can lag the service ──────────────────────────────


def test_it_waits_for_a_late_wifi_interface(monkeypatch, tmp_path):
    """Observed on hardware: the service beat the wireless device to
    readiness, failed, and systemd restarted it eight seconds later — eight
    seconds with no setup network."""
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    monkeypatch.setattr(pt, "_IFACE_POLL_SEC", 0.01)
    sleeps = []
    monkeypatch.setattr(pt.time, "sleep", lambda s: sleeps.append(s))

    attempts = {"n": 0}
    calls = []
    base = _fake_run(calls)

    def run(cmd, **kw):
        if "device status" in " ".join(cmd):
            attempts["n"] += 1
            if attempts["n"] < 3:          # not there yet
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="lo:loopback\n", stderr="")
        return base(cmd, **kw)

    t = _transport(calls, tmp_path)
    t.run = run
    t.expose(_info())
    try:
        assert attempts["n"] >= 3          # polled until it appeared
        assert sleeps                      # and actually waited between tries
    finally:
        t.withdraw()


def test_it_gives_up_eventually_with_a_clear_reason(monkeypatch, tmp_path):
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    monkeypatch.setattr(pt, "_IFACE_WAIT_SEC", 0.05)
    monkeypatch.setattr(pt, "_IFACE_POLL_SEC", 0.01)
    monkeypatch.setattr(pt.time, "sleep", lambda s: None)
    t = pt.PortalTransport(
        ap_ssid="x", ap_psk="y", device_profile="xvf3800_usb",
        ip="127.0.0.1", bind_host="127.0.0.1", port=0,
        state_dir=tmp_path / "state",
        run=lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, stdout="lo:loopback\n", stderr=""),
    )
    with pytest.raises(RuntimeError, match="rfkill-blocked"):
        t.expose(_info())


# ─── telling the customer what went wrong ─────────────────────────────────
#
# The state machine re-raises the AP after a failed Wi-Fi join, with the
# reason in device_info. Nothing surfaced it, so you rejoined to a blank
# form with no hint the password was wrong — and the only evidence was a
# missing config.toml on a device you may not be able to log into.


def _expose_with(monkeypatch, tmp_path, **info_overrides):
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    calls = []
    t = _transport(calls, tmp_path)
    info = _info()
    info.update(info_overrides)
    t.expose(info)
    return t


def test_a_failed_join_is_explained_on_the_form(monkeypatch, tmp_path):
    t = _expose_with(monkeypatch, tmp_path, status="wifi_failed",
                     error="Secrets were required, but not provided")
    try:
        _s, body, _h = _get(t, "/")
        assert "password wasn" in body              # the password, by name
        assert "Secrets were required" in body      # nmcli's own words
    finally:
        t.withdraw()


def test_a_taken_room_is_explained_on_the_form(monkeypatch, tmp_path):
    t = _expose_with(monkeypatch, tmp_path, status="room_taken")
    try:
        _s, body, _h = _get(t, "/")
        assert "already in use" in body
    finally:
        t.withdraw()


def test_a_first_attempt_shows_no_error(monkeypatch, tmp_path):
    t = _expose_with(monkeypatch, tmp_path)      # awaiting_provision
    try:
        _s, body, _h = _get(t, "/")
        assert "Check the password" not in body
        assert 'class="err"' not in body
    finally:
        t.withdraw()


def test_the_error_never_echoes_the_password(monkeypatch, tmp_path):
    t = _expose_with(monkeypatch, tmp_path, status="wifi_failed",
                     error="bad key: hunter2")
    try:
        # The device only ever stores nmcli's message, but assert the form
        # doesn't reflect a submitted password back either.
        _s, body = _post(t, "/provision", {
            "ssid": "HomeNet", "psk": "s3cret-pw", "room": "", "room_custom": "!!!",
        })
        assert "s3cret-pw" not in body
    finally:
        t.withdraw()


# ─── surveying the neighbourhood ──────────────────────────────────────────
#
# Found on hardware: the access point came up perfectly and the form said
# "No networks found in the last scan — type the name exactly". The wait for
# the wireless device lived inside _start_ap(), which runs AFTER the scan,
# so the AP survived the boot race and the scan lost it — on a slower boot
# the same image had listed two networks.


def _late_radio_run(calls, *, ready_on=2):
    """nmcli against a host whose wireless device appears on the ``ready_on``
    lookup. Before then there is no wifi device, and a scan therefore
    reports nothing at all rather than failing."""
    base = _fake_run(calls)
    seen = {"n": 0}

    def run(cmd, **kw):
        joined = " ".join(cmd)
        if "device status" in joined:
            seen["n"] += 1
            if seen["n"] < ready_on:
                calls.append(list(cmd))
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="lo:loopback\n", stderr="")
        if "wifi list" in joined and seen["n"] < ready_on:
            calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return base(cmd, **kw)
    return run


def test_the_scan_waits_for_the_radio_instead_of_reporting_no_networks(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    monkeypatch.setattr(pt, "_IFACE_POLL_SEC", 0.01)
    monkeypatch.setattr(pt.time, "sleep", lambda s: None)

    calls: list[list[str]] = []
    t = _transport(calls, tmp_path)
    t.run = _late_radio_run(calls)
    t.expose(_info())
    try:
        assert t.networks == ["HomeNet", "Neighbour"]
    finally:
        t.withdraw()


def test_nothing_is_scanned_before_a_wifi_device_exists(monkeypatch, tmp_path):
    """The ordering itself, so a future edit can't quietly restore the race."""
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    monkeypatch.setattr(pt, "_IFACE_POLL_SEC", 0.01)
    monkeypatch.setattr(pt.time, "sleep", lambda s: None)

    calls: list[list[str]] = []
    t = _transport(calls, tmp_path)
    t.run = _late_radio_run(calls, ready_on=3)
    t.expose(_info())
    try:
        joined = [" ".join(c) for c in calls]
        found = [i for i, c in enumerate(joined) if "device status" in c][-1]
        scan = next(i for i, c in enumerate(joined) if "wifi list" in c)
        assert found < scan
    finally:
        t.withdraw()


def test_the_scan_names_the_interface(portal):
    """Same reason the hotspot does: left to choose, nmcli can pick the p2p
    companion device."""
    scan = next(c for c in portal.calls if "list" in c)
    assert scan[scan.index("ifname") + 1] == "wlan0"


def test_an_empty_scan_is_retried(monkeypatch, tmp_path):
    """A radio that has only just come up answers the first rescan with
    nothing."""
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    monkeypatch.setattr(pt.time, "sleep", lambda s: None)

    calls: list[list[str]] = []
    base = _fake_run(calls)
    tries = {"n": 0}

    def run(cmd, **kw):
        if "wifi list" in " ".join(cmd):
            tries["n"] += 1
            if tries["n"] == 1:
                calls.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return base(cmd, **kw)

    assert pt.scan_networks(run, iface="wlan0") == ["HomeNet", "Neighbour"]
    assert tries["n"] == 2


def test_a_scan_that_never_works_says_why(monkeypatch, caplog):
    """Returning [] in silence is what made a scan that never ran look
    identical to a house with no Wi-Fi in it."""
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    monkeypatch.setattr(pt.time, "sleep", lambda s: None)

    def run(cmd, **kw):
        return subprocess.CompletedProcess(
            cmd, 1, stdout="", stderr="Error: No Wi-Fi device found.")

    with caplog.at_level(logging.WARNING):
        assert pt.scan_networks(run, iface="wlan0", attempts=2) == []
    assert "No Wi-Fi device found" in caplog.text


# ─── the card knows its own hardware ──────────────────────────────────────
#
# Found on hardware: an xvf3800_usb card offered a "Microphone board"
# dropdown showing radxa_zero3w_video. The transport was handed the entire
# profile catalogue, sorted, with nothing selected — so the form defaulted
# to whatever sorts first, and submitting it would have provisioned the
# wrong device profile.


def test_a_prepared_card_does_not_ask_which_mic_board(cfg, monkeypatch):
    from satellite import provisioning_mode as pm
    monkeypatch.setattr(pt.shutil, "which", lambda name: f"/usr/bin/{name}")
    (cfg / "ap.json").write_text(
        json.dumps({"ssid": "Domovoi-Setup-9C1E", "psk": "unit-test-key"})
    )
    (cfg / "image_device_profile").write_text("xvf3800_usb\n")

    transport = pm._default_transport()
    assert transport.profiles == ["xvf3800_usb"]
    body = portal_pages.render_form(networks=[], profiles=transport.profiles,
                                    profile=transport.device_profile)
    assert "Microphone board" not in body


def test_the_declared_board_is_the_selected_one_when_asked(portal):
    """The fixture offers a choice; the card's own profile must win it."""
    _s, body, _h = _get(portal, "/")
    assert 'value="xvf3800_usb" selected' in body
    assert 'value="respeaker_2mic_hat" selected' not in body


# ─── setup over: the hotspot's PROFILE goes too ───────────────────────────
#
# 2026-10-12: taking the hotspot down left its profile saved, and an access
# point profile is always "available" to NetworkManager — a satellite that
# lost its router recovered onto its own setup network and stayed there.


def test_a_successful_setup_deletes_the_hotspot_profile(monkeypatch, tmp_path):
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    calls = []
    t = _transport(calls, tmp_path)
    t.expose(_info())
    exposed = len(calls)
    t.dispose()
    joined = [" ".join(c) for c in calls[exposed:]]
    down = next(i for i, c in enumerate(joined) if f"connection down {pt.AP_CONNECTION}" in c)
    delete = next(i for i, c in enumerate(joined) if f"connection delete id {pt.AP_CONNECTION}" in c)
    assert down < delete


def test_a_retry_after_a_failed_join_keeps_the_profile(monkeypatch, tmp_path):
    """withdraw() is the failed-join path: the hotspot comes back for the
    customer's second try, so its profile is not deleted there."""
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    calls = []
    t = _transport(calls, tmp_path)
    t.expose(_info())
    exposed = len(calls)
    t.withdraw()
    assert not any("connection delete" in " ".join(c) for c in calls[exposed:])


def test_a_profile_that_will_not_delete_does_not_stop_the_reboot(monkeypatch, tmp_path):
    monkeypatch.setattr(pt.shutil, "which", lambda n: f"/usr/bin/{n}")
    t = _transport([], tmp_path, fail_on="connection delete")
    t.expose(_info())
    t.dispose()      # logged, not raised; the boot-time step deletes it later


# ─── only the setup network (security review round 7, R7-SATROOT-1) ──────
#
# The socket listens on every address (the AP's address may not be up yet
# when it binds), so on a Pi 3/4/5 with a network cable the house LAN
# reached the form with no setup key and read the approval code from the
# answer, and code on the device reached it over loopback. A request is
# answered only when it arrived on the setup network's own address.


class _FakeConnection:
    """Just enough of a socket for BaseHTTPRequestHandler: one request in,
    every byte written kept, and a chosen LOCAL address."""

    def __init__(self, local: str, request: bytes) -> None:
        import io

        self.local = local
        self._in = io.BytesIO(request)
        self.sent = bytearray()

    def getsockname(self):
        return (self.local, 80)

    def makefile(self, mode, bufsize=-1):
        assert "r" in mode
        return self._in

    def sendall(self, data) -> None:
        self.sent += bytes(data)

    def settimeout(self, t) -> None:
        pass

    def setsockopt(self, *a) -> None:
        pass


def _device_portal(tmp_path):
    """A portal as a device builds it: the real AP address, never started."""
    t = pt.PortalTransport(ap_ssid="Domovoi-Setup-A4F2", ap_psk="unit-test-key",
                           device_profile="xvf3800_usb", state_dir=tmp_path / "state",
                           run=_fake_run([]))
    assert t.ip == pt.PORTAL_IP == "192.168.4.1"
    t.device_info = {"mac": "b8:27:eb:aa:bb:cc"}
    t.approval_code = "482913"
    return t


def _serve(transport, local, request: bytes, peer: str = "192.168.4.20") -> bytes:
    conn = _FakeConnection(local, request)
    pt._make_handler(transport)(conn, (peer, 50123), None)
    return bytes(conn.sent)


@pytest.mark.parametrize("peer", ["192.168.1.42", "10.0.0.7", "192.168.5.20", "192.168.4.1",
                                  "127.0.0.1", "", "not-an-address"],
                         ids=["house-lan", "other-lan", "next-subnet", "the-pi-itself",
                              "loopback", "blank", "junk"])
def test_the_setup_address_from_off_the_setup_network_is_refused(tmp_path, peer, caplog):
    """Linux takes a packet for 192.168.4.1 on any interface, so a LAN host
    that routes 192.168.4.1 through the Pi's cable address arrives with the
    right LOCAL address. Its own address gives it away."""
    with caplog.at_level(logging.WARNING, logger="satellite.portal_transport"):
        assert _serve(_device_portal(tmp_path), "192.168.4.1", GET_INFO, peer=peer) == b""
    assert "not the setup network" in caplog.text


def test_a_phone_anywhere_on_the_setup_network_is_served(tmp_path):
    for peer in ("192.168.4.2", "192.168.4.254"):
        assert _serve(_device_portal(tmp_path), "192.168.4.1", GET_INFO,
                      peer=peer).startswith(b"HTTP/1.1 200")


GET_INFO = b"GET /device-info HTTP/1.1\r\nHost: 192.168.4.1\r\nConnection: close\r\n\r\n"


def test_a_request_on_the_setup_network_is_served(tmp_path):
    answer = _serve(_device_portal(tmp_path), "192.168.4.1", GET_INFO)
    assert answer.startswith(b"HTTP/1.1 200")
    assert b"b8:27:eb:aa:bb:cc" in answer


@pytest.mark.parametrize("local", ["192.168.1.42", "127.0.0.1", "0.0.0.0", ""],
                         ids=["network-cable", "loopback", "any", "blank"])
def test_a_request_from_anywhere_else_gets_no_answer_at_all(tmp_path, local, caplog):
    with caplog.at_level(logging.WARNING, logger="satellite.portal_transport"):
        assert _serve(_device_portal(tmp_path), local, GET_INFO) == b""
    assert "not the setup network" in caplog.text


def test_the_form_and_the_approval_code_are_never_served_off_the_setup_network(tmp_path):
    t = _device_portal(tmp_path)
    accepted = []
    t.accept = lambda payload: accepted.append(payload)
    form = urllib.parse.urlencode({"ssid": "HomeNet", "psk": PSK, "room": "kitchen"}).encode()
    post = (b"POST /provision HTTP/1.1\r\nHost: 192.168.4.1\r\nConnection: close\r\n"
            b"Content-Type: application/x-www-form-urlencoded\r\n"
            b"Content-Length: " + str(len(form)).encode() + b"\r\n\r\n" + form)
    for local in ("192.168.1.42", "127.0.0.1"):
        assert _serve(t, local, post) == b""
        assert _serve(t, local, b"GET / HTTP/1.1\r\nHost: x\r\n\r\n") == b""
    assert accepted == []
    assert t.phone_seen is False       # not even the "a phone opened it" ring


def test_a_socket_that_cannot_say_its_address_is_refused():
    class Broken:
        def getsockname(self):
            raise OSError("gone")

    assert pt._arrived_on_setup_network(Broken(), pt.PORTAL_IP) is False
    assert pt._arrived_on_setup_network(object(), pt.PORTAL_IP) is False


# ─── the listening socket is tied to the hotspot (R7F-SAT-2) ─────────────


class _RecordingSocket:
    def __init__(self, fail: bool = False) -> None:
        self.opts: list[tuple] = []
        self.fail = fail

    def setsockopt(self, *args) -> None:
        if self.fail:
            raise PermissionError("not permitted")
        self.opts.append(args)


def test_the_portal_socket_is_tied_to_the_hotspot_interface(monkeypatch, caplog):
    import socket as _socket

    monkeypatch.setattr(_socket, "SO_BINDTODEVICE", 25, raising=False)
    server = types.SimpleNamespace(socket=_RecordingSocket())
    pt._bind_to_interface(server, "wlan0")
    assert server.socket.opts == [(_socket.SOL_SOCKET, 25, b"wlan0\0")]
    # Where it can't be set, the portal still serves, and says so.
    bad = types.SimpleNamespace(socket=_RecordingSocket(fail=True))
    pt._bind_to_interface(bad, "wlan0")
    assert "couldn't tie the listening socket to wlan0" in caplog.text


def test_only_the_wildcard_bind_is_tied(monkeypatch):
    tied: list[str] = []
    monkeypatch.setattr(pt, "_bind_to_interface", lambda server, iface: tied.append(iface))
    t = pt.PortalTransport(ap_ssid="Domovoi-Setup-A4F2", ap_psk="unit-test-key",
                           device_profile="xvf3800_usb", profiles=["xvf3800_usb"],
                           ip="127.0.0.2", bind_host="127.0.0.2", port=0,
                           server_factory=_QuickServer)
    t._start_server(iface="wlan0")
    t._stop_server()
    assert tied == []
    t.bind_host = "0.0.0.0"
    monkeypatch.setattr(t, "_server_factory", lambda addr, handler: types.SimpleNamespace(
        serve_forever=lambda: None, shutdown=lambda: None, server_close=lambda: None))
    t._start_server(iface="wlan0")
    t._stop_server()
    assert tied == ["wlan0"]
