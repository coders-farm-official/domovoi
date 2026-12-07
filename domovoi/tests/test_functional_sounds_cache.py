"""ft.py / vt.py's per-user cache of the core's rendered sound clips.

Static: the cache root is a pytest tmp dir (FT_CACHE_DIR), nothing renders.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SUITE = Path(__file__).resolve().parents[2] / "tests" / "functional"
REPO = Path(__file__).resolve().parents[2]


def _load(name: str, filename: str):
    sys.path.insert(0, str(SUITE))
    try:
        spec = importlib.util.spec_from_file_location(name, SUITE / filename)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(SUITE))


@pytest.fixture(scope="module")
def sc():
    return _load("functional_sounds_cache_probe", "_sounds_cache.py")


@pytest.fixture(scope="module")
def ft():
    return _load("ft_sounds_cache_probe", "ft.py")


VOICE = {"v.onnx": "aa", "v.onnx.json": "bb"}
ENV = {"TTS_ENGINE": "piper", "TTS_PIPER_VOICE": "v"}


def test_the_key_covers_the_clip_inputs(sc) -> None:
    inputs = {p.relative_to(REPO).as_posix() for p in sc.clip_inputs(REPO)}
    assert "domovoi/canned_sounds.py" in inputs
    assert any(p.startswith("domovoi/phonemizer/") for p in inputs)
    # The baseline seeds the greeting bank.
    assert "domovoi/db/migrations/V001__baseline.sql" in inputs


def test_the_key_is_stable_and_changes_with_voice_and_env(sc) -> None:
    k = sc.cache_key(REPO, VOICE, ENV)
    assert len(k) == 16 and k == sc.cache_key(REPO, dict(VOICE), dict(ENV))
    assert sc.cache_key(REPO, {**VOICE, "v.onnx": "cc"}, ENV) != k
    assert sc.cache_key(REPO, VOICE, {**ENV, "BOT_NAME": "Kiwi"}) != k
    # An unrelated variable does not split the cache.
    assert sc.cache_key(REPO, VOICE, {**ENV, "WHISPER_MODEL": "small"}) == k


def test_the_key_changes_with_the_canned_lines(sc, tmp_path) -> None:
    repo = tmp_path / "repo"
    (repo / "domovoi" / "db" / "migrations").mkdir(parents=True)
    (repo / "domovoi" / "canned_sounds.py").write_text("A = 'one'\n", encoding="utf-8")
    (repo / "domovoi" / "db" / "migrations" / "V001__x.sql").write_text(
        "insert into client_greetings values ('hi');\n", encoding="utf-8")
    (repo / "domovoi" / "db" / "migrations" / "V002__y.sql").write_text("create table t ();\n", encoding="utf-8")
    k1 = sc.cache_key(repo, VOICE, ENV)
    (repo / "domovoi" / "db" / "migrations" / "V002__y.sql").write_text("create table u ();\n", encoding="utf-8")
    assert sc.cache_key(repo, VOICE, ENV) == k1          # not a seed migration
    (repo / "domovoi" / "canned_sounds.py").write_text("A = 'two'\n", encoding="utf-8")
    assert sc.cache_key(repo, VOICE, ENV) != k1


def _clips(d: Path) -> None:
    (d / "voices" / "norman").mkdir(parents=True)
    (d / "voices" / "norman" / "network_issues.mp3").write_bytes(b"mp3")
    (d / "voices" / "norman" / "network_issues.voice").write_text("piper|v\nabc\n", encoding="utf-8")
    (d / "voices" / "norman" / "sample.mp3").write_bytes(b"mp3")


def test_save_then_seed_round_trips_once(sc, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FT_CACHE_DIR", str(tmp_path / "cache"))
    run1 = tmp_path / "run1" / "sounds"
    assert sc.seed(run1, "k1") == 0                      # no cache yet
    _clips(run1)
    assert sc.save(run1, "k1") is True
    assert sc.save(run1, "k1") is False                  # written once
    assert sc.cache_dir("k1") == tmp_path / "cache" / "sounds-k1"
    run2 = tmp_path / "run2" / "sounds"
    assert sc.seed(run2, "k1") == 2
    assert (run2 / "voices" / "norman" / "network_issues.voice").read_text(encoding="utf-8") == "piper|v\nabc\n"
    assert not any(p.name.startswith(".ft-cache") for p in run2.rglob("*"))
    assert sc.seed(tmp_path / "run3", "other") == 0
    assert not list((tmp_path / "cache").glob("*.tmp-*"))


def test_nothing_rendered_is_not_cached(sc, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FT_CACHE_DIR", str(tmp_path / "cache"))
    empty = tmp_path / "sounds"
    empty.mkdir()
    assert sc.save(empty, "k") is False
    assert not sc.cache_dir("k").exists()


def test_a_cache_without_its_marker_is_ignored_and_replaced(sc, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FT_CACHE_DIR", str(tmp_path / "cache"))
    half = sc.cache_dir("k")
    half.mkdir(parents=True)
    (half / "junk.mp3").write_bytes(b"x")
    assert sc.seed(tmp_path / "s", "k") == 0
    run = tmp_path / "run" / "sounds"
    _clips(run)
    assert sc.save(run, "k") is True
    assert not (half / "junk.mp3").exists()


def test_the_default_root_is_under_the_user_profile(sc, monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("FT_CACHE_DIR", raising=False)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert sc.cache_root() == tmp_path / ".domovoi-ft-cache"


def test_the_health_wait_is_fifteen_minutes_with_progress(ft, monkeypatch, tmp_path) -> None:
    assert ft.CORE_HEALTH_TIMEOUT == 900.0
    clock = {"t": 0.0}
    fake = SimpleNamespace(time=lambda: clock["t"],
                           sleep=lambda s: clock.__setitem__("t", clock["t"] + s))
    monkeypatch.setattr(ft, "time", fake)      # ft's own name only, not the time module
    lines: list[str] = []
    calls = {"n": 0}

    def pred():
        calls["n"] += 1
        return clock["t"] >= 150

    sounds = tmp_path / "sounds"
    _clips(sounds)
    log = tmp_path / "core.out.log"
    log.write_text("boot\nclip sample.mp3 regenerated\n", encoding="utf-8")
    assert ft.wait_for(pred, 900, "core health", interval=3.0,
                       progress=ft.core_boot_progress(sounds, log), log=lines.append)
    assert len(lines) == 2
    assert "2 sound clips rendered" in lines[0] and "regenerated" in lines[0]
    assert lines[0].startswith("still waiting for core health: 6")
    with pytest.raises(SystemExit, match="timed out after 10s"):
        ft.wait_for(lambda: False, 10, "x", interval=1.0)
