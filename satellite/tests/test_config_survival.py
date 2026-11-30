"""A Pi's config.toml that doesn't load, or holds a level logging refuses,
never stops the client at every start (security review round 7,
R7-SATROOT-2).

One unsigned set_config frame with ``log.level = "x"`` was written to
config.toml (the loader never looked at the level), and at the next start
``logging.basicConfig`` raised before anything else ran: the unit restarted
every five seconds for good, and a Pi has no keyboard or SSH to fix it. The
frame is refused now (test_remote_config.py), and a file already on disk is
survived: an unknown level starts on INFO, and a config that doesn't load
runs on the last good copy (config.toml.good) or on the defaults of the
settings that broke it.
"""

from __future__ import annotations

import logging
import sys

import pytest

from satellite import engine_platform
from satellite.tests._client_import import import_client

client = import_client()

PI = '[device]\nprofile = "xvf3800_usb"\n[satellite]\nroom_id = "kitchen"\n' \
     'domovoi_url = "ws://192.168.1.20:6370"\n'


class _CameUp(Exception):
    """Raised by the first thing main() does after starting logging."""


@pytest.fixture
def started(monkeypatch):
    """main() up to the line after logging starts; the config it got is
    kept. The root logger has no handlers, so logging.basicConfig really
    runs (under pytest it would otherwise do nothing, and a level it
    refuses would never be noticed)."""
    seen: dict = {}

    def came_up(cfg):
        seen["cfg"] = cfg
        raise _CameUp

    monkeypatch.setattr(engine_platform, "is_windows_pc", came_up)
    monkeypatch.setattr(logging.root, "handlers", [])
    monkeypatch.setattr(logging.root, "level", logging.root.level)
    monkeypatch.setattr(client, "_LAST_GOOD_ARMED", {})

    def run(path, ready: bool = True):
        """``ready``: the run then proves itself, as the first `ready` with
        the microphone open does (_note_session_accepted), and its config
        becomes the last good copy."""
        with pytest.raises(_CameUp):
            client.main(["--config", str(path)])
        if ready:
            client._commit_last_good()
        return seen["cfg"]

    return run


def _write(tmp_path, extra: str = ""):
    path = tmp_path / "config.toml"
    path.write_text(PI + extra, encoding="utf-8")
    return path


# ─── an unknown level ─────────────────────────────────────────────────────

def test_a_pi_starts_on_info_and_says_the_level_was_ignored():
    cfg = client.Config.from_toml({"device": {"profile": "xvf3800_usb"}, "log": {"level": "x"}})
    assert cfg.log_level == "INFO"
    assert any("log level" in note for note in cfg.settings_ignored)


def test_a_laptop_starts_on_info_too():
    profile = "windows_pc" if sys.platform == "win32" else "generic_pc"
    doc = {"device": {"profile": profile},
           "satellite": {"room_id": "study", "domovoi_url": "ws://192.168.1.20:6370",
                         "server_fingerprint": "SHA256:4gq+pNW/lnGijI3MZ4vGYczKK6r6YgmCylej3GSSoOA"},
           "log": {"level": "nonsense"}}
    cfg = client.Config.from_toml(doc)
    assert cfg.log_level == "INFO" and cfg.settings_ignored == ()


@pytest.mark.parametrize("level", ["debug", "WARNING", "warn", "CRITICAL"])
def test_the_levels_logging_knows_still_load(level):
    cfg = client.Config.from_toml({"device": {"profile": "xvf3800_usb"}, "log": {"level": level}})
    assert cfg.log_level == level.upper() and cfg.settings_ignored == ()


def test_starting_logging_never_raises(monkeypatch):
    monkeypatch.setattr(logging.root, "handlers", [])
    monkeypatch.setattr(logging.root, "level", logging.root.level)
    client._start_logging("x")
    assert logging.root.level == logging.INFO and logging.root.handlers


def test_a_stored_unknown_level_does_not_crash_loop(tmp_path, started):
    """The file the frame used to write: the client comes up, on INFO, and
    the file is left as it is."""
    path = _write(tmp_path, '[log]\nlevel = "x"\n')
    before = path.read_text(encoding="utf-8")
    cfg = started(path)
    assert cfg.log_level == "INFO"
    assert path.read_text(encoding="utf-8") == before


# ─── a config that doesn't load ───────────────────────────────────────────

def test_with_no_good_copy_the_broken_settings_go_back_to_their_defaults(tmp_path, started):
    path = _write(tmp_path, '[wake]\nack_mode = "fanfare"\nthreshold = 0.6\n[log]\nlevel = "x"\n')
    with pytest.raises(ValueError):
        client.Config.load(path)
    cfg = started(path)
    assert cfg.wake_ack_mode in client.ACK_MODES and cfg.log_level == "INFO"
    assert cfg.wake_threshold == 0.6                 # the good settings are kept
    assert cfg.room_id == "kitchen"
    # The repaired config is the good copy now: the broken lines left out,
    # everything else as the file has it.
    good = (tmp_path / "config.toml.good").read_text(encoding="utf-8")
    assert "threshold = 0.6" in good and "fanfare" not in good and 'level = "x"' not in good
    assert path.read_text(encoding="utf-8").count("fanfare") == 1     # the file is untouched


def test_a_clean_start_keeps_a_good_copy_and_a_broken_file_runs_on_it(tmp_path, started):
    path = _write(tmp_path, '[wake]\nack_mode = "chime"\n[log]\nlevel = "DEBUG"\n')
    started(path)
    good = tmp_path / "config.toml.good"
    assert good.read_text(encoding="utf-8") == path.read_text(encoding="utf-8")
    path.write_text(PI + '[wake]\nack_mode = "fanfare"\n[log]\nlevel = "x"\n', encoding="utf-8")
    cfg = started(path)
    assert cfg.wake_ack_mode == "chime" and cfg.log_level == "DEBUG"
    # A broken file never becomes the good copy.
    assert "fanfare" not in good.read_text(encoding="utf-8")


def test_an_invalid_value_that_loads_takes_the_good_copy_s_value(tmp_path, started):
    path = _write(tmp_path, '[log]\nlevel = "WARNING"\n')
    started(path)
    path.write_text(PI + '[log]\nlevel = "x"\n', encoding="utf-8")
    cfg = started(path)
    assert cfg.log_level == "WARNING" and cfg.settings_ignored == ()


def test_only_the_broken_setting_comes_from_the_good_copy(tmp_path, started):
    """Review of the first cut: every setting that differed from the copy
    was taken back, and the copy never refreshed while anything stayed
    ignored, so each later dashboard change reverted at every restart."""
    # "Speaker", not this board's default "Array": the card must visibly
    # come from the copy.
    path = _write(tmp_path, '[wake]\nthreshold = 0.5\n[audio]\noutput_mixer_card = "Speaker"\n')
    started(path)
    good = tmp_path / "config.toml.good"
    assert "threshold = 0.5" in good.read_text(encoding="utf-8")
    # A dashboard change since (0.8), and a mixer card the room can't use.
    path.write_text(PI + '[wake]\nthreshold = 0.8\n[audio]\noutput_mixer_card = "0 -D file"\n',
                    encoding="utf-8")
    assert client.Config.load(path).settings_ignored        # loads, the card ignored
    cfg = started(path)
    assert cfg.wake_threshold == 0.8                        # the change stays
    assert cfg.output_mixer_card == "Speaker"               # the card from the copy
    assert cfg.settings_ignored == ()
    # The copy is refreshed from what runs, so the next restart keeps 0.8.
    text = good.read_text(encoding="utf-8")
    assert "threshold = 0.8" in text and 'output_mixer_card = "Speaker"' in text
    assert started(path).wake_threshold == 0.8


def test_a_file_that_is_not_toml_runs_on_the_good_copy(tmp_path, started):
    path = _write(tmp_path)
    started(path)
    path.write_text(PI + "[wake\nthreshold = = 0.5\n", encoding="utf-8")
    cfg = started(path)
    assert cfg.room_id == "kitchen"


def test_the_whole_copy_never_brings_back_an_old_server_or_room(tmp_path, started):
    path = _write(tmp_path)
    started(path)                       # the copy: ws://192.168.1.20, kitchen
    moved = PI.replace("192.168.1.20", "192.168.1.21").replace('"kitchen"', '"den"')
    # Broken outside the dashboard's settings: only the whole copy loads.
    path.write_text(moved + '[pc]\nserver_search = "bogus"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        client.Config.load(path)
    cfg = started(path, ready=False)
    assert cfg.domovoi_url == "ws://192.168.1.21:6370" and cfg.room_id == "den"


# ─── the copy is written by a run that proved itself, not at load ────────

def test_a_config_is_not_the_good_copy_until_the_server_accepts_the_run(tmp_path, started):
    path = _write(tmp_path)
    started(path, ready=False)
    assert not (tmp_path / "config.toml.good").exists()
    client._commit_last_good()
    assert (tmp_path / "config.toml.good").read_text(encoding="utf-8") == PI
    assert client._commit_last_good() is False         # once per run


def _boot_mic(sat, monkeypatch, opens):
    """The boot opener with the microphone faked: it opens only for the
    input devices in ``opens``."""
    tried = []

    def fake_start(*, fatal):
        tried.append(sat.cfg.input_device)
        if sat.cfg.input_device not in opens:
            raise OSError(f"Error querying device {sat.cfg.input_device!r}")
        return True

    monkeypatch.setattr(sat, "_start_voice_input", fake_start)
    sat._start_voice_input_at_boot()
    return tried


def test_a_microphone_set_config_named_wrong_falls_back_and_the_room_comes_back(started, monkeypatch):
    """A set_config naming a device this Pi doesn't have loads cleanly, and
    the stream then failed at every boot before the client connected, so
    no frame could undo it. The next boot opens the last good copy's
    microphone instead, and that run (not the broken file) is the copy."""
    path = client.CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(PI + '[audio]\ninput_device = "reSpeaker XVF3800"\n', encoding="utf-8")
    started(path)                                     # proven: the copy names the array
    # The frame passes the screen (a device name has only a shape rule) and
    # is merged as _apply_config_changes merges it.
    from satellite import remote_config

    change = {"audio.input_device": "No Such Mic"}
    assert remote_config.screen(change, pc=False) == (change, [])
    assert client._merge_into_config(path, change, client.Config.load(path), "set_config")
    assert 'input_device = "No Such Mic"' in path.read_text(encoding="utf-8")

    cfg = started(path, ready=False)                  # the next boot
    sat = client.Satellite(cfg)
    tried = _boot_mic(sat, monkeypatch, opens={"reSpeaker XVF3800"})
    assert tried == ["No Such Mic", "reSpeaker XVF3800"]
    assert sat.cfg.input_device == "reSpeaker XVF3800"
    client._commit_last_good()                        # the server accepts it
    good = path.with_name("config.toml.good").read_text(encoding="utf-8")
    assert 'input_device = "reSpeaker XVF3800"' in good and "No Such Mic" not in good


def test_with_no_good_copy_the_default_microphone_is_tried(tmp_path, started, monkeypatch):
    path = _write(tmp_path, '[audio]\ninput_device = "No Such Mic"\n')
    sat = client.Satellite(started(path, ready=False))
    monkeypatch.setattr(client, "CONFIG_PATH", path)
    tried = _boot_mic(sat, monkeypatch, opens={None})
    assert tried == ["No Such Mic", None]


def test_a_microphone_that_never_opens_still_stops_the_client(tmp_path, started, monkeypatch):
    path = _write(tmp_path, '[audio]\ninput_device = "No Such Mic"\n')
    sat = client.Satellite(started(path, ready=False))
    with pytest.raises(OSError, match="No Such Mic"):
        _boot_mic(sat, monkeypatch, opens=set())
    assert not (tmp_path / "config.toml.good").exists()


def test_with_nothing_to_run_on_it_still_says_why(tmp_path, monkeypatch):
    """No good copy and a file that is not TOML: nothing can be repaired,
    and the error is the file's own, as before."""
    path = tmp_path / "config.toml"
    path.write_text("[device\nprofile = 1\n", encoding="utf-8")
    monkeypatch.setattr(engine_platform, "is_windows_pc", lambda cfg: pytest.fail("came up"))
    with pytest.raises(ValueError):
        client.main(["--config", str(path)])
