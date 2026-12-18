"""Kids' room listen-in (1.6.0), the satellite side: the hello's
``listen_light`` says the LEDs really run, and a listen-in's
``dropin_start`` (``listen_in: true``) holds the call's solid red light."""

from __future__ import annotations

import threading
from pathlib import Path

from satellite import leds

ROOT = Path(__file__).resolve().parents[2]


class _Driver:
    native_states = False

    def set_pixel(self, *a):
        pass

    def show(self):
        pass

    def clear(self):
        pass

    def close(self):
        pass


def _running(cfg: leds.LEDConfig) -> leds.LEDController:
    c = leds.LEDController(cfg)
    c._driver = _Driver()
    c._thread = threading.Thread(target=lambda: None)
    c._thread.is_alive = lambda: True   # type: ignore[method-assign]
    return c


def test_can_show_only_when_the_light_really_shows():
    assert _running(leds.LEDConfig(enabled=True, brightness=16)).can_show() is True
    # LEDs off in the config, brightness zero, or no driver (no SPI, no
    # xvf_host): no light, so the hello says false.
    assert _running(leds.LEDConfig(enabled=False, brightness=16)).can_show() is False
    assert _running(leds.LEDConfig(enabled=True, brightness=0)).can_show() is False
    assert leds.LEDController(leds.LEDConfig(enabled=True, brightness=16)).can_show() is False
    noop = _running(leds.LEDConfig(enabled=True, brightness=16))
    noop._driver = leds._NoOpDriver()
    assert noop.can_show() is False


def test_hello_declares_listen_light_and_the_call_light_is_solid_red():
    src = (ROOT / "satellite" / "client.py").read_text(encoding="utf-8")
    assert '"listen_light": bool(getattr(self, "_leds", None) is not None and self._leds.can_show()),' in src
    # A listen-in rides the call path: _enter_dropin sets the call's solid
    # red, and the command turns during a call put it back.
    enter = src[src.index("def _enter_dropin"):src.index("DROPIN_REPLY_WAIT_SEC = 8.0")]
    assert 'payload.get("listen_in")' in enter
    assert 'self._leds.set_state("dropin")' in enter
    assert src.count('self._leds.set_state("dropin")') >= 4
