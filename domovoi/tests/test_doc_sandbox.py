"""The locked-down document worker (DOC-2; domovoi/doc_sandbox,
scripts/linux/doc-sandbox.sh).

The last test installs the real units into systemd and reads documents
through them; it runs on CI only (a Linux runner with passwordless sudo).
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

from domovoi import doc_sandbox
from domovoi.doc_sandbox import serve

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "linux" / "doc-sandbox.sh"
UNITS = REPO / "scripts" / "linux" / "units"

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="unix sockets, Linux")
posix_bash = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="runs the bash script (POSIX)")


def test_a_local_worker_gets_no_settings_or_secrets(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:hunter2@localhost/x")
    monkeypatch.setenv("SEARXNG_SECRET", "s")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    env = doc_sandbox.worker_env()
    assert "DATABASE_URL" not in env and "SEARXNG_SECRET" not in env
    assert env["LC_ALL"] == "C.UTF-8" and env["PYTHONIOENCODING"] == "utf-8"
    assert any(k.upper() == "PATH" for k in env)


async def test_no_socket_means_the_caller_runs_the_worker(monkeypatch, tmp_path):
    monkeypatch.setenv(doc_sandbox.SOCKET_ENV, str(tmp_path / "nothing.sock"))
    assert await doc_sandbox.run("read", send={}, receive={}, timeout=5) is None


def test_the_unit_takes_no_path_for_a_file_name(tmp_path):
    for name in ("../x", "/etc/passwd", ".hidden", "a/b", "", "a\n"):
        with pytest.raises(ValueError):
            serve.receive(io.BytesIO(b"x"), {"files": [[name, 1]]}, tmp_path)
    with pytest.raises(ValueError):
        serve.receive(io.BytesIO(b"{}"), {"files": [["request.json", 2]], "bind": {"path": "../x"}}, tmp_path)


def test_the_unit_binds_paths_and_answers_only_what_the_worker_made(tmp_path):
    serve.receive(io.BytesIO(b"{}abc"),
                  {"files": [["request.json", 2], ["doc.pdf", 3]], "bind": {"path": "doc.pdf"}}, tmp_path)
    assert json.loads((tmp_path / "request.json").read_text())["path"] == str(tmp_path / "doc.pdf")
    names = ("result.json", "doc.pdf", "out.bin")
    before = {n: serve._stamp(tmp_path / n) for n in names}
    (tmp_path / "result.json").write_bytes(b"ok")
    out = io.BytesIO()
    serve.answer(out, 0, tmp_path, names, before)
    head, body = out.getvalue().split(b"\n", 1)
    assert json.loads(head) == {"rc": 0, "files": [["result.json", 2]]} and body == b"ok"


@linux_only
def test_the_unit_refuses_to_work_unlocked(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("SECRET=1")
    lo = tmp_path / "dev-lo"
    lo.write_text("h\nh\n    lo: 0 0\n")
    wide = tmp_path / "dev-wide"
    wide.write_text("h\nh\n    lo: 0 0\n  eth0: 0 0\n")
    other = os.getuid() + 1
    assert serve.not_locked_down(os.getuid(), env_file, lo) == "it runs as the service user"
    assert serve.not_locked_down(other, env_file, wide) == "it can reach the network"
    assert serve.not_locked_down(other, env_file, lo) == "it can read the settings file"
    env_file.write_text("")
    assert serve.not_locked_down(other, env_file, lo) == ""
    assert serve.not_locked_down(other, env_file, lo, hidden=(tmp_path / "gone",)) == ""
    assert "outside its lock" in serve.not_locked_down(other, env_file, lo, hidden=(lo,))


async def _fake_unit(path: Path, hello: dict, reply: bytes = b""):
    async def client(reader, writer):
        writer.write(json.dumps(hello).encode() + b"\n")
        if hello.get("ready"):
            line = await reader.readline()
            if line:
                await reader.readexactly(sum(size for _n, size in json.loads(line)["files"]))
                if reply == b"hang":
                    await reader.read()
                else:
                    writer.write(reply)
        writer.close()

    return await asyncio.start_unix_server(client, str(path))


@linux_only
async def test_only_a_unit_that_never_took_the_job_is_worked_around(monkeypatch, tmp_path):
    (tmp_path / "request.json").write_text("{}")
    send = {"request.json": tmp_path / "request.json"}
    receive = {"result.json": (tmp_path / "result.json", 10)}
    cases = [
        ({"ready": False, "why": "it can reach the network"}, b"", None),
        # From here the document is in the unit: a failure is the job's.
        ({"ready": True}, b"", -1),
        ({"ready": True}, b'{"rc": 0, "files": [["../../evil", 1]]}\nx', -1),
        ({"ready": True}, b'{"rc": 0, "files": [["result.json", 11]]}\n' + b"x" * 11, -1),
        ({"ready": True}, b'{"rc": 0, "files": [["result.json", 5]]}\nx', -1),
        ({"ready": True}, b'{"rc": 0, "files": [["result.json", 2]]}\nok', 0),
    ]
    for i, (hello, reply, want) in enumerate(cases):
        sock = tmp_path / f"s{i}"
        monkeypatch.setenv(doc_sandbox.SOCKET_ENV, str(sock))
        server = await _fake_unit(sock, hello, reply)
        async with server:
            got = await doc_sandbox.run("read", send=send, receive=receive, timeout=5)
        assert got == want, (i, got)
    assert (tmp_path / "result.json").read_bytes() == b"ok"
    assert not list(tmp_path.glob("*.part")) and not (tmp_path.parent / "evil").exists()
    sock = tmp_path / "slow"
    monkeypatch.setenv(doc_sandbox.SOCKET_ENV, str(sock))
    server = await _fake_unit(sock, {"ready": True}, b"hang")
    async with server:
        with pytest.raises(asyncio.TimeoutError):
            await doc_sandbox.run("read", send=send, receive=receive, timeout=0.3)


@linux_only
async def test_once_required_a_job_is_never_worked_around(monkeypatch, tmp_path):
    marker = tmp_path / "required"
    marker.write_text("")
    monkeypatch.setenv(doc_sandbox.REQUIRED_ENV, str(marker))
    monkeypatch.setenv(doc_sandbox.TROUBLE_ENV, str(tmp_path / "trouble"))
    (tmp_path / "request.json").write_text("{}")
    send = {"request.json": tmp_path / "request.json"}
    receive = {"result.json": (tmp_path / "result.json", 10)}
    # No socket at all.
    monkeypatch.setenv(doc_sandbox.SOCKET_ENV, str(tmp_path / "gone"))
    with pytest.raises(doc_sandbox.SandboxDown, match="Restart Domovoi from Settings"):
        await doc_sandbox.run("read", send=send, receive=receive, timeout=5)
    assert doc_sandbox.trouble() is None  # not after one
    # Not locked down; died before answering; its worker did not load.
    for i, (hello, reply) in enumerate([({"ready": False, "why": "x"}, b""), ({"ready": True}, b""),
                                        ({"ready": True}, b'{"rc": 71, "files": []}\n')]):
        sock = tmp_path / f"s{i}"
        monkeypatch.setenv(doc_sandbox.SOCKET_ENV, str(sock))
        server = await _fake_unit(sock, hello, reply)
        async with server:
            with pytest.raises(doc_sandbox.SandboxDown):
                await doc_sandbox.run("read", send=send, receive=receive, timeout=5)
    assert doc_sandbox.trouble() == doc_sandbox.DOWN_MESSAGE
    # A check that passes rewrites the marker: what failed before it is old.
    later = (tmp_path / "trouble").stat().st_mtime + 5
    os.utime(marker, (later, later))
    assert doc_sandbox.trouble() is None
    # One job that goes through clears the count.
    sock = tmp_path / "ok"
    monkeypatch.setenv(doc_sandbox.SOCKET_ENV, str(sock))
    server = await _fake_unit(sock, {"ready": True}, b'{"rc": 0, "files": []}\n')
    async with server:
        assert await doc_sandbox.run("read", send=send, receive=receive, timeout=5) == 0
    assert not (tmp_path / "trouble").exists()


@linux_only
async def test_a_stopped_worker_is_the_units_fault_and_a_crash_is_not(monkeypatch, tmp_path):
    marker = tmp_path / "required"
    marker.write_text("")
    monkeypatch.setenv(doc_sandbox.REQUIRED_ENV, str(marker))
    monkeypatch.setenv(doc_sandbox.TROUBLE_ENV, str(tmp_path / "trouble"))
    for rc, stopped in ((-15, True), (-11, False), (-9, False)):
        sock = tmp_path / f"s{-rc}"
        monkeypatch.setenv(doc_sandbox.SOCKET_ENV, str(sock))
        server = await _fake_unit(sock, {"ready": True}, b'{"rc": %d, "files": []}\n' % rc)
        async with server:
            if stopped:
                with pytest.raises(doc_sandbox.SandboxDown):
                    await doc_sandbox.run("read", send={}, receive={}, timeout=5)
            else:
                assert await doc_sandbox.run("read", send={}, receive={}, timeout=5) == rc


@linux_only
async def test_a_job_waits_for_the_check_and_one_it_cut_off_runs_again(monkeypatch, tmp_path):
    marker, flag, sock = tmp_path / "required", tmp_path / "checking", tmp_path / "s"
    marker.write_text("")
    flag.write_text("")
    for name, path in ((doc_sandbox.REQUIRED_ENV, marker), (doc_sandbox.CHECKING_ENV, flag),
                       (doc_sandbox.TROUBLE_ENV, tmp_path / "trouble"), (doc_sandbox.SOCKET_ENV, sock)):
        monkeypatch.setenv(name, str(path))
    monkeypatch.setattr(doc_sandbox, "CHECK_WAIT_SEC", 0.3)
    with pytest.raises(doc_sandbox.SandboxDown, match="Try again in a moment"):
        await doc_sandbox.run("read", send={}, receive={}, timeout=5)

    monkeypatch.setattr(doc_sandbox, "CHECK_WAIT_SEC", 10.0)
    ok = await _fake_unit(tmp_path / "ok", {"ready": True}, b'{"rc": 0, "files": []}\n')

    async def finish_check():
        await asyncio.sleep(0.4)
        (tmp_path / "ok").rename(sock)
        flag.unlink()

    async with ok:
        task = asyncio.ensure_future(finish_check())
        assert await doc_sandbox.run("read", send={}, receive={}, timeout=5) == 0
        await task

    # Cut off by a check that started meanwhile: once more, after it.
    calls = []

    async def once(*_a):
        calls.append(1)
        if len(calls) == 1:
            flag.write_text("")
            asyncio.get_running_loop().call_later(0.3, flag.unlink)
            raise doc_sandbox._Fault("stopped")
        return 0

    monkeypatch.setattr(doc_sandbox, "_run_once", once)
    assert await doc_sandbox.run("read", send={}, receive={}, timeout=5) == 0 and len(calls) == 2
    assert not (tmp_path / "trouble").exists()


async def test_a_scan_the_worker_cannot_draw_is_set_aside_not_failed(monkeypatch):
    from types import SimpleNamespace

    from domovoi.scan_reader import runner as scans

    updates: list[dict] = []

    async def update(_id, **cols):
        updates.append(cols)

    async def down(*_a, **_k):
        raise doc_sandbox.SandboxDown()

    monkeypatch.setattr(scans, "_update", update)
    monkeypatch.setattr(scans, "SANDBOX_RETRY_SEC", 0.0)
    reader = scans.Runner(vision=object(), ocr_fn=down)
    monkeypatch.setattr(reader, "_read", down)
    job = SimpleNamespace(id="abcdef12-0000", attempts=1)
    for n in range(scans.SANDBOX_TRIES):
        assert reader.set_aside() == [], n
        await reader.run_job(job)
    assert reader.set_aside() == [job.id]
    assert all(u["state"] == "queued" and u["attempts"] == 0 and u["started_at"] is None for u in updates)


@linux_only
async def test_the_installers_check_never_runs_a_job_here(monkeypatch, tmp_path):
    monkeypatch.setenv(doc_sandbox.SOCKET_ENV, str(tmp_path / "gone"))
    monkeypatch.setattr(doc_sandbox, "checking", True)
    with pytest.raises(doc_sandbox.SandboxDown):
        await doc_sandbox.run("read", send={}, receive={}, timeout=5)


@linux_only
def test_a_worker_that_does_not_load_says_so(tmp_path):
    import socket

    ours, theirs = socket.socketpair()
    with ours, theirs:
        assert serve.work(ours, "domovoi.no_such_worker", tmp_path) == serve.NOT_STARTED
    assert serve.NOT_STARTED == doc_sandbox.NOT_STARTED


@posix_bash
def test_the_units_are_written_for_this_box():
    def render(unit, repo="/srv/dv", venv="/srv/dv/.venv", user="nobody", systemd="259"):
        return subprocess.run(["bash", str(SCRIPT), "render", unit, "--repo", repo, "--venv", venv, "--user", user],
                              capture_output=True, text=True, timeout=30,
                              env={**os.environ, "DOC_SANDBOX_SYSTEMD": systemd})

    text = render("domovoi-docworker@.service", venv="/opt/venvs/x").stdout
    assert "ExecStart=/opt/venvs/x/bin/python -m domovoi.doc_sandbox.serve" in text
    assert "BindReadOnlyPaths=/srv/dv/domovoi /opt/venvs/x" in text
    assert "InaccessiblePaths=-/srv/dv/domovoi/.env" in text and "/opt/domovoi" not in text.split("[Service]")[1]
    assert "SocketUser=nobody" in render("domovoi-docworker.socket").stdout
    # Below 257 (no PrivatePIDs=) each instance gets a user of its own.
    assert "User=dj-%i" not in text
    assert "\nDynamicUser=yes\nUser=dj-%i\n" in render("domovoi-docworker@.service", systemd="255").stdout
    bad = render("domovoi-docworker.socket", repo="/srv/a b")
    assert bad.returncode == 3 and not bad.stdout.startswith("[Unit]")


def test_the_unit_keeps_its_lock():
    text = (UNITS / "domovoi-docworker@.service").read_text(encoding="utf-8")
    for line in ("DynamicUser=yes", "PrivateNetwork=yes", "IPAddressDeny=any", "ProtectSystem=strict",
                 "ProtectHome=tmpfs", "NoNewPrivileges=yes", "CapabilityBoundingSet=",
                 "RestrictAddressFamilies=AF_UNIX", "TemporaryFileSystem=/run:ro", "PrivatePIDs=yes"):
        assert f"\n{line}\n" in text, line
    assert "docker" not in "".join(l for l in text.splitlines() if l.startswith("SupplementaryGroups="))
    assert "\nSocketMode=0600\n" in (UNITS / "domovoi-docworker.socket").read_text(encoding="utf-8")


def test_both_installers_run_the_helper():
    for name in ("provision.sh", "apply-update.sh"):
        assert "doc-sandbox.sh" in (REPO / "scripts" / "linux" / name).read_text(encoding="utf-8"), name
    from domovoi import git_version

    assert "doc-sandbox" in git_version._WARN_DETAIL_STEPS


def test_the_check_runs_every_kind_of_job():
    text = (REPO / "domovoi" / "doc_sandbox" / "__main__.py").read_text(encoding="utf-8")
    for call in ('"txt"', '"xlsx"', '"pdf"', '"docx"', '"odt"', '"image"', '"table"', '"markdown"', "to_docx(",
                 "render.prepare(", "render.output(", "pages.render("):
        assert call in text, call


async def test_the_checks_opendocument_file_is_readable(tmp_path):
    from domovoi.doc_extract import extract
    from domovoi.doc_sandbox.__main__ import WORD, make_odt

    make_odt(tmp_path / "a.odt")
    assert WORD in str(extract(tmp_path / "a.odt", "odt")["parts"])


async def test_a_spreadsheet_prints_from_the_jobs_nameless_copy(monkeypatch):
    from openpyxl import Workbook

    from domovoi.printing import render

    book = Workbook()
    book.active.append(["item", "boiler"])
    with render.Workdir() as w:
        book.save(w.input())  # "input": no .xlsx ending, as a print job has it
        made = await render.prepare(w, kind="table", paper=[612, 792], title="t", pages=None, ext=".xlsx")
    assert made["pages_total"] == 1


def test_the_unit_keeps_numpy_to_one_thread():
    text = (UNITS / "domovoi-docworker@.service").read_text(encoding="utf-8")
    assert "OPENBLAS_NUM_THREADS=1" in text and "OMP_NUM_THREADS=1" in text
    assert "/var/spool -/var/snap" in text


# ── the real thing, on CI ────────────────────────────────────────────────

def _sudo(*args: str, timeout: float = 400) -> subprocess.CompletedProcess:
    return subprocess.run(["sudo", "-n", *args], capture_output=True, text=True, timeout=timeout)


def _can_install() -> bool:
    if not (sys.platform.startswith("linux") and os.environ.get("GITHUB_ACTIONS")
            and Path("/run/systemd/system").is_dir() and shutil.which("sudo")):
        return False
    return _sudo("true", timeout=20).returncode == 0


PROBE = r"""
import os, socket, sys
def tried(f):
    try:
        f()
        return "OPEN"
    except Exception as e:
        return "shut"
repo, home_file = sys.argv[1], sys.argv[2]
print("uid", os.getuid())
print("env", tried(lambda: (open(repo + "/domovoi/.env").read(1) or (_ for _ in ()).throw(OSError()))))
print("home", tried(lambda: open(home_file).read()))
print("repo-file", tried(lambda: open(repo + "/pyproject.toml").read()))
print("docker", tried(lambda: socket.socket(socket.AF_UNIX).connect("/run/docker.sock")))
print("resolver", tried(lambda: os.stat("/run/systemd/resolve")))
print("dbus", tried(lambda: os.stat("/run/dbus")))
print("net", tried(lambda: socket.create_connection(("1.1.1.1", 443), 3)))
print("local", tried(lambda: socket.create_connection(("127.0.0.1", 5432), 3)))
print("write", tried(lambda: open(repo + "/domovoi/x", "w")))
print("code", tried(lambda: open(repo + "/domovoi/__init__.py").read()))
"""


@pytest.mark.skipif(not _can_install(), reason="installs real systemd units: CI's Linux runner only")
async def test_real_units_read_documents_and_keep_everything_else_shut(monkeypatch, tmp_path):
    import getpass

    from domovoi.doc_extract import runner
    from domovoi.printing import render
    from domovoi.richdoc import runner as docx_runner
    from domovoi.scan_reader import pages

    user, venv = getpass.getuser(), sys.prefix
    args = ["--repo", str(REPO), "--venv", venv, "--user", user]
    env_file = REPO / "domovoi" / ".env"
    made_env = not env_file.exists()
    if made_env:
        # Only a name no setting has: other tests' workers read this file too.
        env_file.write_text("DOC_SANDBOX_PROBE_SECRET=1\n")
        env_file.chmod(0o600)
    secret = Path(os.path.expanduser("~" + user)) / "domovoi-doc-sandbox-probe"
    secret.write_text("secret")
    try:
        got = _sudo("bash", str(SCRIPT), "install", *args)
        journal = _sudo("journalctl", "-n", "60", "--no-pager", "-u", "domovoi-docworker*").stdout
        assert got.returncode == 0, got.stdout + got.stderr + journal
        assert got.stdout.strip().splitlines()[-1] == "installed", got.stdout
        installed = _sudo("cat", "/etc/systemd/system/domovoi-docworker@.service").stdout
        version = int(_sudo("systemctl", "--version").stdout.split()[1].split(".")[0])
        kept = "\nPrivatePIDs=yes\n" in installed
        own_user = "\nUser=dj-%i\n" in installed
        warnings.warn(f"DOC-2 real units: systemd {version}, PrivatePIDs {'kept' if kept else 'dropped'}, "
                      f"a user per job: {own_user}")
        assert (kept and not own_user) if version >= 257 else own_user, installed
        assert Path(doc_sandbox.REQUIRED_PATH).is_file()
        monkeypatch.setenv(doc_sandbox.REQUIRED_ENV, doc_sandbox.REQUIRED_PATH)
        monkeypatch.setenv(doc_sandbox.SOCKET_ENV, doc_sandbox.SOCKET_PATH)

        async def not_here(*_a, **_k):
            raise AssertionError("fell back to a local worker: " + doc_sandbox.last_why)

        for module in (runner, render, pages, docx_runner):
            monkeypatch.setattr(module, "_run_here", not_here)

        doc = tmp_path / "note.txt"
        doc.write_text("The boiler was serviced on Tuesday.\n")
        doc.chmod(0o600)  # the worker's user can't open it: only its bytes go over
        read = await runner.extract(doc, "txt")
        assert "boiler" in json.dumps(read["parts"])

        with render.Workdir() as w:
            w.input().write_text("Print me.\n")
            made = await render.prepare(w, kind="text", paper=[612, 792], title="t", pages=None)
            assert made["pages_total"] == 1 and made["thumbs"]
            sent = await render.output(w, format="pwg", pages=None, dpi=150, paper=[612, 792], gray=True)
            assert sent["bytes"] == w.output().stat().st_size > 0
            pdf = tmp_path / "scan.pdf"
            shutil.copyfile(w.path / "doc.pdf", pdf)
        assert await pages.count(pdf) == 1
        png = await pages.render(pdf, 1, tmp_path / "page.png", dpi=72)
        assert png.read_bytes()[:4] == b"\x89PNG"
        assert (await docx_runner.to_docx("<p>hello</p>"))[:2] == b"PK"

        # A worker left over, stopped so it never notices the hang-up (what a
        # hostile document could do to itself), is ended before the check.
        import socket

        held = socket.socket(socket.AF_UNIX)
        held.connect(doc_sandbox.SOCKET_PATH)
        assert b'"ready": true' in held.recv(200)

        def instances() -> str:
            return _sudo("systemctl", "list-units", "--no-legend", "--plain", "--state=active",
                         "domovoi-docworker@*").stdout.strip()

        name = instances().split()[0]
        _sudo("systemctl", "kill", "--signal=STOP", name)
        again = _sudo("bash", str(SCRIPT), "install", *args, timeout=600)
        assert again.returncode == 0, again.stdout + again.stderr
        assert instances() == "" and Path(doc_sandbox.REQUIRED_PATH).is_file()
        held.close()

        # An instance stopped in the middle of a job (an update pressed
        # during a long scan) is the unit's fault, never the document's.
        many = tmp_path / "many.txt"
        many.write_text("a line\n" * 6000)
        with render.Workdir() as w:
            w.input().write_bytes(many.read_bytes())
            await render.prepare(w, kind="text", paper=[612, 792], title="t", pages=None, thumbs=False)
            job = asyncio.ensure_future(render.output(w, format="pwg", pages=None, dpi=600,
                                                      paper=[612, 792], gray=False))

            def busy() -> str | None:
                for unit_name in _sudo("systemctl", "list-units", "--no-legend", "--plain", "--state=active",
                                       "domovoi-docworker@*").stdout.split():
                    if not unit_name.startswith("domovoi-docworker@"):
                        continue
                    main = _sudo("systemctl", "show", "-p", "MainPID", "--value", unit_name).stdout.strip()
                    if main not in ("", "0") and _sudo("pgrep", "-P", main).returncode == 0:
                        return unit_name
                return None

            unit_name = None
            for _ in range(100):
                unit_name = await asyncio.to_thread(busy)
                if unit_name or job.done():
                    break
                await asyncio.sleep(0.1)
            assert unit_name and not job.done(), "the job was over before it could be stopped"
            await asyncio.to_thread(_sudo, "systemctl", "stop", unit_name)
            with pytest.raises(render.RenderFailed, match="Restart Domovoi"):
                await job

        # What that same lock lets a compromised worker reach: the unit's own
        # settings, running a probe instead of the worker.
        unit = _sudo("cat", "/etc/systemd/system/domovoi-docworker@.service").stdout
        skip = ("Type", "User", "StandardInput", "StandardOutput", "StandardError", "ExecStart", "RuntimeMaxSec",
                "TimeoutStopSec", "KillMode", "OOMPolicy")
        props: list[str] = []
        for line in unit.split("[Service]", 1)[1].splitlines():
            if "=" in line and not line.startswith("#") and line.split("=", 1)[0] not in skip:
                props += ["-p", line]
        probe = _sudo("systemd-run", "--quiet", "--pipe", "--wait", "--collect", *props,
                      f"{venv}/bin/python", "-c", PROBE, str(REPO), str(secret))
        seen = dict(line.split(" ", 1) for line in probe.stdout.splitlines())
        assert seen.pop("uid", None) not in (None, "0", str(os.getuid())), probe.stdout + probe.stderr
        assert seen.pop("code", None) == "OPEN"
        assert seen == {k: "shut" for k in ("env", "home", "repo-file", "docker", "resolver", "dbus", "net", "local", "write")}, seen
    finally:
        _sudo("bash", str(SCRIPT), "remove")
        secret.unlink(missing_ok=True)
        if made_env:
            env_file.unlink(missing_ok=True)
