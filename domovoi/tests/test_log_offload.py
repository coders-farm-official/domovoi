"""Log lines are written off the event loop (domovoi/log_offload.py).

A write can take seconds on a stalled disk; on the loop it stops the house.
"""

from __future__ import annotations

import ast
import io
import logging
import threading
import time
from pathlib import Path

import pytest

from domovoi import log_offload

ROOT = Path(log_offload.__file__).resolve().parents[1]


class Slow(logging.StreamHandler):
    """A handler whose writes wait until ``gate`` opens."""

    def __init__(self) -> None:
        super().__init__(io.StringIO())
        self.gate = threading.Event()
        self.threads: list[str] = []
        self.setFormatter(logging.Formatter("%(levelname)s %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        self.gate.wait(30)
        self.threads.append(threading.current_thread().name)
        super().emit(record)


@pytest.fixture
def offloaded(monkeypatch):
    """One private logger with a slow handler, wrapped as the server wraps."""
    monkeypatch.setattr(log_offload, "_writer", log_offload._Writer())
    monkeypatch.setattr(log_offload, "_requested", True)
    monkeypatch.setattr(log_offload, "_active", False)
    slow = Slow()
    logger = logging.getLogger("test.offload")
    logger.handlers, logger.propagate = [slow], False
    logger.setLevel(logging.INFO)
    assert log_offload.install([logger]) == 1
    yield logger, slow
    slow.gate.set()
    log_offload.flush(10)
    logger.handlers = []


def test_logging_never_waits_for_the_write(offloaded) -> None:
    logger, slow = offloaded
    words = ["first"]
    t0 = time.monotonic()
    logger.info("said %s", words)
    words[0] = "changed"                 # the line is as it was when logged
    logger.warning("second")
    assert time.monotonic() - t0 < 5 and slow.stream.getvalue() == ""
    assert log_offload.flush(0.1) is False
    slow.gate.set()
    assert log_offload.flush(10) is True
    assert slow.stream.getvalue().splitlines() == ["INFO said ['first']", "WARNING second"]
    assert set(slow.threads) == {"domovoi-log"}


def test_a_full_queue_drops_the_oldest_and_says_so(offloaded, monkeypatch) -> None:
    logger, slow = offloaded
    said: list[int] = []
    monkeypatch.setattr(log_offload, "_say_dropped", said.append)
    monkeypatch.setattr(log_offload, "MAX_QUEUED", 5)
    for n in range(50):
        logger.info("line %d", n)
    slow.gate.set()
    assert log_offload.flush(10)
    lines = slow.stream.getvalue().splitlines()
    assert lines[-1] == "INFO line 49" and len(lines) < 12
    assert said and sum(said) == 50 - len(lines)


async def test_a_stop_writes_the_queue_and_goes_back_to_direct_writes(offloaded) -> None:
    """uvicorn ends the process by raising the signal again after the
    lifespan: atexit never runs, so the end of the lifespan must write."""
    import contextlib

    logger, slow = offloaded
    root = logging.getLogger()
    root_before = list(root.handlers)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        yield
        logger.warning("teardown")

    async with log_offload.around(lifespan)(None):
        logger.info("running")
        assert isinstance(logger.handlers[0], log_offload.OffLoopHandler)
        # The disk answers a little after the stop began: it has to wait.
        threading.Timer(0.3, slow.gate.set).start()
    root.handlers[:] = root_before
    assert slow.stream.getvalue().splitlines() == ["INFO running", "WARNING teardown"]
    # pytest adds its own handler to a logger that doesn't propagate.
    assert logger.handlers[0] is slow


def test_a_traceback_survives_the_queue(offloaded) -> None:
    logger, slow = offloaded
    slow.gate.set()
    try:
        raise ValueError("boom")
    except ValueError:
        logger.exception("failed")
    assert log_offload.flush(10)
    assert "ValueError: boom" in slow.stream.getvalue()


def test_nothing_is_wrapped_unless_the_server_asked(monkeypatch) -> None:
    monkeypatch.setattr(log_offload, "_requested", False)
    monkeypatch.setattr(log_offload, "_active", False)
    handler = logging.StreamHandler(io.StringIO())
    logger = logging.getLogger("test.offload.not")
    logger.handlers = [handler]
    assert log_offload.install([logger]) == 0
    assert log_offload.wrap(handler) is handler and logger.handlers == [handler]
    logger.handlers = []


@pytest.mark.parametrize("module", ["domovoi/main.py", "web/backend/main.py"])
def test_both_servers_ask_for_it_and_start_programs_off_the_loop(module: str) -> None:
    tree = ast.parse((ROOT / module).read_text(encoding="utf-8"))
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    called = {ast.unparse(n.func) for n in ast.walk(main) if isinstance(n, ast.Call)}
    assert {"log_offload.request", "offloop_spawn.install"} <= called
    source = (ROOT / module).read_text(encoding="utf-8")
    assert "log_offload.install" in source and "log_offload.around(lifespan)" in source
