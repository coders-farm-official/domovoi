"""No helper program is started on the event loop.

December 2026: a house froze again and again until the loop watchdog
restarted it. In five of the last six freeze reports the loop was starting a
program (``docker`` for a plugin's watchdog, for Friend Houses and for the
music player check; ``nvidia-smi`` for a dashboard page) on a disk that was
stalling. :mod:`domovoi.offloop_spawn` starts them in a thread instead.

The first tests read the source, so a new blocking call on a loop path
fails here; the rest start real programs.
"""

from __future__ import annotations

import ast
import asyncio
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from domovoi import executors, offloop_spawn

PACKAGE = Path(offloop_spawn.__file__).resolve().parent

#: Calls that start or wait for a program on the calling thread.
BLOCKING = {
    "subprocess.run", "subprocess.Popen", "subprocess.call", "subprocess.check_call",
    "subprocess.check_output", "subprocess.getoutput", "subprocess.getstatusoutput",
    "os.system", "os.popen",
}

#: The paths a freeze report named, and their neighbours: (module, function).
LOOP_PATHS = [
    ("handlers/homelab.py", "_query_gpus"),
    ("handlers/homelab.py", "recent_gpus"),
    ("mpd_provisioner.py", "_run_docker"),
    ("docker_names.py", "_docker"),
    ("friend_houses/tor_runtime.py", "_docker"),
    ("main.py", "admin_hardware"),
    ("main.py", "lifespan"),
    ("house_backup/routes.py", "backup_restore"),
]


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return "?"


def _own_calls(fn: ast.AST):
    """The calls ``fn`` itself makes (not those of functions defined in it,
    which run wherever they are handed to)."""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Call):
            yield node
        stack.extend(ast.iter_child_nodes(node))


def _sources():
    for path in PACKAGE.rglob("*.py"):
        if "tests" not in path.relative_to(PACKAGE).parts:
            yield path, ast.parse(path.read_text(encoding="utf-8"))


def _function(module: str, name: str) -> ast.AsyncFunctionDef:
    tree = ast.parse((PACKAGE / module).read_text(encoding="utf-8"))
    found = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == name]
    assert found, f"{module}: no async def {name}"
    return found[0]


def test_no_coroutine_calls_a_blocking_subprocess_function() -> None:
    bad = []
    for path, tree in _sources():
        for fn in ast.walk(tree):
            if isinstance(fn, ast.AsyncFunctionDef):
                bad += [f"{path.name}:{c.lineno} {fn.name}: {_dotted(c.func)}"
                        for c in _own_calls(fn) if _dotted(c.func) in BLOCKING]
    assert bad == []


@pytest.mark.parametrize("module,name", LOOP_PATHS)
def test_the_paths_a_freeze_named_do_not_block(module: str, name: str) -> None:
    called = {_dotted(c.func) for c in _own_calls(_function(module, name))}
    assert not called & BLOCKING
    # Blocking helpers these paths once called directly.
    assert not {d for d in called if d.endswith((
        "jobs.start_restore", ".compose_services", ".update_unit_state", "self_restart.underway"))}


def test_the_dashboard_reads_the_gpus_through_the_cache() -> None:
    called = {_dotted(c.func) for c in _own_calls(_function("main.py", "admin_hardware"))}
    assert "recent_gpus" in called and "_query_gpus" not in called


def test_the_server_installs_the_off_loop_start() -> None:
    tree = ast.parse((PACKAGE / "main.py").read_text(encoding="utf-8"))
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    assert "offloop_spawn.install" in {_dotted(c.func) for c in _own_calls(main)}


def test_nothing_keeps_its_own_reference_to_the_standard_start() -> None:
    """``install`` replaces the attribute on ``asyncio``; a name imported
    from it would keep the blocking one."""
    bad = [f"{path.name}:{n.lineno}" for path, tree in _sources() for n in ast.walk(tree)
           if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("asyncio")
           and any(a.name.startswith("create_subprocess") for a in n.names)]
    assert bad == []


def test_install_replaces_both_and_leaves_posix_spawn_off(monkeypatch) -> None:
    for owner in (asyncio, asyncio.subprocess):
        for name in ("create_subprocess_exec", "create_subprocess_shell"):
            monkeypatch.setattr(owner, name, getattr(owner, name))
    monkeypatch.setattr(subprocess, "_USE_POSIX_SPAWN", True, raising=False)
    assert offloop_spawn.install() is (sys.platform != "win32")
    if sys.platform != "win32":
        assert asyncio.create_subprocess_exec is offloop_spawn.create_subprocess_exec
        assert asyncio.subprocess.create_subprocess_exec is offloop_spawn.create_subprocess_exec
        assert subprocess._USE_POSIX_SPAWN is False


# ─── real programs ───────────────────────────────────────────────────────

posix = pytest.mark.skipif(sys.platform == "win32", reason="the server's start is for Linux")
PIPE = asyncio.subprocess.PIPE


def _loops():
    yield pytest.param(asyncio.new_event_loop, id="asyncio")
    try:
        import uvloop
    except ImportError:
        return
    yield pytest.param(uvloop.new_event_loop, id="uvloop")


def _run(factory, coroutine):
    with asyncio.Runner(loop_factory=factory) as runner:
        return runner.run(coroutine)


def _python(code: str) -> tuple[str, str, str]:
    return (sys.executable, "-c", code)


@posix
@pytest.mark.parametrize("factory", _loops())
def test_input_output_and_exit_code(factory) -> None:
    async def go():
        proc = await offloop_spawn.create_subprocess_exec(
            *_python("import sys; d = sys.stdin.read(); print(d.upper(), end=''); "
                     "print('oops', file=sys.stderr); sys.exit(3)"),
            stdin=PIPE, stdout=PIPE, stderr=PIPE)
        assert isinstance(proc, asyncio.subprocess.Process)
        out, err = await asyncio.wait_for(proc.communicate(b"hello" * 50_000), 60)
        return out, err, proc.returncode

    out, err, code = _run(factory, go())
    assert out == b"HELLO" * 50_000 and err.strip() == b"oops" and code == 3


@posix
@pytest.mark.parametrize("factory", _loops())
def test_a_missing_program_raises_and_a_running_one_can_be_killed(factory) -> None:
    async def go():
        with pytest.raises(FileNotFoundError):
            await offloop_spawn.create_subprocess_exec("/no/such/program")
        proc = await offloop_spawn.create_subprocess_exec(*_python("import time; time.sleep(60)"),
                                                          stdout=PIPE)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(proc.communicate(), 0.3)
        proc.kill()
        return await asyncio.wait_for(proc.wait(), 30)

    assert _run(factory, go()) != 0


@posix
@pytest.mark.parametrize("factory", _loops())
def test_the_loop_keeps_running_while_a_program_is_slow_to_start(factory, monkeypatch) -> None:
    real = subprocess.Popen
    threads: list[str] = []

    def slow(*args, **kwargs):
        threads.append(threading.current_thread().name)
        time.sleep(1.0)                       # a stalled disk
        return real(*args, **kwargs)

    monkeypatch.setattr(offloop_spawn.subprocess, "Popen", slow)

    async def go():
        ticks = 0
        start = asyncio.ensure_future(offloop_spawn.create_subprocess_exec(*_python("pass")))
        while not start.done():
            await asyncio.sleep(0.02)
            ticks += 1
        await (await start).wait()
        return ticks

    assert _run(factory, go()) > 10
    assert threads[0].startswith("domovoi-spawn")


@posix
@pytest.mark.parametrize("how", ["cancelled", "timed out"])
def test_a_program_nobody_waits_for_any_more_is_ended(how: str, monkeypatch) -> None:
    real = subprocess.Popen
    started: list[subprocess.Popen] = []

    def slow(*args, **kwargs):
        time.sleep(0.5)
        started.append(real(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(offloop_spawn.subprocess, "Popen", slow)
    if how == "timed out":
        monkeypatch.setattr(offloop_spawn, "SPAWN_TIMEOUT_SEC", 0.1)

    async def go():
        task = asyncio.ensure_future(offloop_spawn.create_subprocess_exec(
            *_python("import time; time.sleep(60)")))
        if how == "cancelled":
            await asyncio.sleep(0.1)
            task.cancel()
        with pytest.raises((asyncio.CancelledError, asyncio.TimeoutError)):
            await task
        for _ in range(500):
            if started and started[0].returncode is not None:
                return
            await asyncio.sleep(0.02)

    asyncio.run(go())
    assert started and started[0].returncode is not None
    with pytest.raises(ProcessLookupError):
        os.kill(started[0].pid, 0)


@posix
def test_a_start_still_waiting_its_turn_never_happens(monkeypatch) -> None:
    release = threading.Event()
    threads = executors.POOL_SIZES["spawn"]
    blockers = [executors.pool("spawn").submit(release.wait, 30) for _ in range(threads)]
    calls: list[object] = []
    monkeypatch.setattr(offloop_spawn.subprocess, "Popen", lambda *a, **k: calls.append(a))

    async def go():
        task = asyncio.ensure_future(offloop_spawn.create_subprocess_exec(*_python("pass")))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    try:
        asyncio.run(go())
    finally:
        release.set()
        for blocker in blockers:
            blocker.result(30)
    executors.pool("spawn").submit(lambda: None).result(30)
    assert calls == []


def test_starting_programs_has_its_own_pool() -> None:
    assert executors.POOL_SIZES["spawn"] >= 2
