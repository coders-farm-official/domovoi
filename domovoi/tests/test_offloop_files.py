"""File work stays off the event loop (2026-12-25: a stalled disk froze the
house through the audiobook indexer and through a logged exception's
traceback). DB-free: a fake session stands in for ``audiobooks``."""

from __future__ import annotations

import asyncio
import io
import linecache
import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from domovoi import host_media, log_privacy, mpd_library_sync, recent_problems
from domovoi.config import settings
from domovoi.friend_houses import received_files
from domovoi.workers import audiobook_indexer

TOKEN = "hh-offloop-secret-token"


class _Rows:
    def __init__(self, rows: list[tuple] | None = None) -> None:
        self._rows = rows or []

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return self._rows


class _Books:
    def __init__(self, rows: list[tuple]) -> None:
        self.rows = rows

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _Rows:
        sql = " ".join(str(stmt).split())
        if sql.startswith("SELECT id, file_path, is_folder FROM audiobooks"):
            return _Rows(self.rows)
        if sql.startswith("INSERT INTO audiobooks"):
            return _Rows([(True,)])
        return _Rows()

    async def commit(self) -> None:
        pass


def test_the_audiobook_indexer_never_touches_the_disk_on_the_loop(monkeypatch, tmp_path) -> None:
    root = tmp_path / "Books"
    (root / "Folder Book").mkdir(parents=True)
    (root / "Folder Book" / "01.mp3").write_bytes(b"ID3")
    (root / "Single.m4b").write_bytes(b"x")
    monkeypatch.setattr(settings, "audiobooks_dir", str(root))
    # One stored book that is gone, so pruning looks at the disk too.
    db = _Books([(7, str(root / "Gone.m4b"), False)])

    @asynccontextmanager
    async def scope():
        yield db

    async def no_marks(_lib):
        return set()

    async def no_ffprobe(_path):
        return None, None

    monkeypatch.setattr(audiobook_indexer, "session_scope", scope)
    monkeypatch.setattr(received_files, "raw_rels_now", no_marks)
    monkeypatch.setattr(audiobook_indexer, "_ffprobe_chapters", no_ffprobe)
    monkeypatch.setattr("domovoi.clients.mpd.iter_mpd_clients", lambda: [])

    loop_thread: list[int] = []
    on_loop: list[str] = []

    def watch(owner, name):
        real = getattr(owner, name)

        def call(path, *args, **kwargs):
            if (loop_thread and threading.get_ident() == loop_thread[0]
                    and str(path).startswith(str(tmp_path))):
                on_loop.append(f"{name} {path}")
            return real(path, *args, **kwargs)

        monkeypatch.setattr(owner, name, call)

    for name in ("exists", "is_dir", "is_file", "iterdir", "stat", "resolve", "open", "glob"):
        watch(Path, name)
    watch(os, "scandir")

    async def walk(**kw):
        loop_thread[:] = [threading.get_ident()]
        try:
            return await audiobook_indexer.index_audiobooks_dir(**kw)
        finally:
            loop_thread.clear()

    counts = asyncio.run(walk())
    assert counts == {"scanned": 2, "inserted": 2, "errors": 0, "pruned": 1}
    assert on_loop == []

    # A walk that finds nothing, with a path the caller just deleted.
    for p in (root / "Folder Book" / "01.mp3", root / "Single.m4b"):
        p.unlink()
    (root / "Folder Book").rmdir()
    counts = asyncio.run(walk(removed=[root / "Gone.m4b"]))
    assert counts["pruned"] == 1
    assert on_loop == []


def test_the_hosts_changed_paths_are_looked_at_off_the_loop(monkeypatch, tmp_path) -> None:
    for name in host_media.LIBRARY_SETTINGS:
        monkeypatch.setattr(settings, name, str(tmp_path / name))
        (tmp_path / name).mkdir()
    song = tmp_path / "music_dir" / "a.mp3"
    song.write_bytes(b"ID3")

    async def nothing(*_a, **_k):
        return 0

    async def indexed(*_a, **_k):
        return {"inserted": 0}

    monkeypatch.setattr(mpd_library_sync, "update_rooms_for", nothing)
    monkeypatch.setattr(host_media, "_tell_web", nothing)
    monkeypatch.setattr("domovoi.workers.library_indexer.index_paths", indexed)
    monkeypatch.setattr(audiobook_indexer, "index_audiobooks_dir", indexed)
    monkeypatch.setattr(settings, "audiobook_indexer_enabled", True)
    monkeypatch.setattr(host_media, "_runner", host_media._Runner())

    loop_thread: list[int] = []
    on_loop: list[str] = []
    for name in ("exists", "is_dir", "is_file", "stat", "resolve"):
        real = getattr(Path, name)

        def call(path, *args, _real=real, _name=name, **kwargs):
            if loop_thread and threading.get_ident() == loop_thread[0]:
                on_loop.append(f"{_name} {path}")
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(Path, name, call)

    async def go():
        loop_thread.append(threading.get_ident())
        out = await host_media.accept_off_loop(
            [str(song), str(tmp_path / "audiobooks_dir" / "gone.m4b")])
        await host_media._runner.task
        loop_thread.clear()
        return out

    assert asyncio.run(go())["queued"] == 2
    assert on_loop == []
    # The batch ran to its end (the runner only logs a failure).
    assert {"music", "audiobooks"} <= set(host_media._runner.last_result or {})


def _raise_chain() -> None:
    try:
        raise KeyError(f"http://x/a?device_token={TOKEN}")
    except KeyError as e:
        raise ValueError(f"bad url http://x/b?token={TOKEN}") from e


def _watch_linecache(monkeypatch) -> list[tuple[str, int]]:
    reads: list[tuple[str, int]] = []
    for name in ("getline", "getlines", "checkcache", "updatecache"):
        real = getattr(linecache, name)

        def call(*args, _real=real, _name=name, **kwargs):
            reads.append((_name, threading.get_ident()))
            return _real(*args, **kwargs)

        monkeypatch.setattr(linecache, name, call)
    return reads


def _log_chain(out: io.StringIO) -> tuple[logging.LogRecord, str]:
    """Log a chained exception through a real handler and the problem
    buffer; the record and the buffered line."""
    log_privacy.install()
    log = logging.getLogger("domovoi.tests.offloop")
    seen: list[logging.LogRecord] = []
    handler = logging.StreamHandler(out)
    handler.setFormatter(logging.Formatter("%(message)s"))
    keep = logging.Handler()
    keep.emit = seen.append
    buffer = recent_problems.ProblemBuffer()
    for h in (handler, keep, buffer):
        log.addHandler(h)
    try:
        try:
            _raise_chain()
        except ValueError:
            log.exception("boom")
    finally:
        for h in (handler, keep, buffer):
            log.removeHandler(h)
    return seen[0], buffer.lines()[0]["message"]


def test_an_exception_logged_on_the_loop_reads_no_source_and_is_scrubbed(monkeypatch) -> None:
    linecache.clearcache()
    reads = _watch_linecache(monkeypatch)
    out = io.StringIO()

    async def run():
        return threading.get_ident(), _log_chain(out)

    loop_thread, (record, line) = asyncio.run(run())
    assert [name for name, ident in reads if ident == loop_thread] == []
    text = out.getvalue()
    assert TOKEN not in text + line + record.exc_text
    assert "KeyError" in text and "ValueError: bad url" in text and "token=***" in text
    assert "in _raise_chain" in text and "direct cause" in text
    assert text.index("KeyError") < text.index("ValueError: bad url")
    assert "raise ValueError" not in text      # no source lines
    assert "ValueError: bad url http://x/b?token=***" in line


def test_an_exception_logged_off_the_loop_keeps_its_source_lines(monkeypatch) -> None:
    reads = _watch_linecache(monkeypatch)     # the positive control for above
    out = io.StringIO()
    record, _line = _log_chain(out)
    assert reads
    assert "raise ValueError" in record.exc_text and TOKEN not in out.getvalue()


def test_a_traceback_that_cannot_be_prepared_is_left_out(monkeypatch) -> None:
    def broken(_exc_info):
        raise RuntimeError("no")

    monkeypatch.setattr(log_privacy, "_exception_text", broken)
    out = io.StringIO()
    record, _line = _log_chain(out)
    assert record.exc_text.startswith("(traceback left out")
    assert TOKEN not in out.getvalue()


def test_grouped_exceptions_are_printed_without_source(monkeypatch) -> None:
    async def run():
        try:
            _raise_chain()
        except ValueError as e:
            inner = e
        group = ExceptionGroup("several", [inner, OSError("disk")])
        return log_privacy._exception_text((type(group), group, None))

    text = asyncio.run(run())
    for part in ("ExceptionGroup: several", "Sub-exception 1:", "Sub-exception 2:", "OSError: disk"):
        assert part in text


def test_a_very_long_chain_says_that_it_was_cut() -> None:
    error: BaseException = KeyError("the root")
    for n in range(60):
        newer = ValueError(f"link {n}")
        newer.__cause__ = error
        error = newer
    text = log_privacy._traceback_without_source(type(error), error, None)
    assert text.startswith("[older exceptions left out]")
    assert text.endswith("ValueError: link 59") and "the root" not in text


def test_a_group_nested_too_deep_says_that_it_was_cut() -> None:
    group: BaseException = OSError("innermost")
    for n in range(14):
        group = ExceptionGroup(f"level {n}", [group])
    text = log_privacy._traceback_without_source(type(group), group, None)
    assert "[more exceptions left out]" in text and "innermost" not in text
