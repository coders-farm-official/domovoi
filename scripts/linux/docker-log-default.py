"""Domovoi's default cap on container logs: Docker's daemon.json.

Docker's default log file for a container grows for as long as the container
exists. The containers Domovoi makes itself carry their own cap
(domovoi/docker-compose.yml, domovoi/container_logs.py); this gives every
other container on the box the same one by default, a plugin's among them,
without the plugin having to ask.

Run as root by scripts/linux/provision.sh (units step) and
scripts/linux/apply-update.sh (reconcile_docker_log_default), from the
verified copy, as ``python3 -I``: the standard library only.

What it does, and only this:

* adds ``"log-driver": "json-file"`` with ``"log-opts"`` (three files of
  10 MB) to daemon.json, keeping everything else in the file;
* never when the file already names a log driver or log options, when Docker
  is started with ``--log-driver`` / ``--log-opt`` (the same setting in both
  places stops Docker from starting), when the file is a link or not a JSON
  object, or when how Docker is started can't be read;
* checks the new file with ``dockerd --validate`` where Docker has it;
* never restarts Docker. It applies to containers made after Docker next
  starts (a reboot, or a restart for another reason).

The last line it prints starts ``docker-log-default:``; ``set:`` after that
means it changed the file. Exit status 1 only when it tried and failed.
``--check``: change nothing; status 1 when a run would change the file.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

LOG_DRIVER = "json-file"
LOG_OPTS = {"max-size": "10m", "max-file": "3"}
LOG_FLAGS = ("--log-driver", "--log-opt")


class LeftAlone(Exception):
    """Nothing to do; the message says why."""


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)


def docker_start_line() -> str:
    """How Docker is started: the unit's ExecStart, environment and
    environment files, and the running daemon's command line. Raises LeftAlone when systemd can't say."""
    try:
        unit = _run(["systemctl", "show", "docker.service", "-p", "ExecStart", "-p", "Environment"])
        files = _run(["systemctl", "show", "docker.service", "-p", "EnvironmentFiles", "--value"])
        pid = _run(["systemctl", "show", "docker.service", "-p", "MainPID", "--value"])
    except (OSError, subprocess.TimeoutExpired):
        raise LeftAlone("can't tell how Docker is started on this computer") from None
    if unit.returncode != 0:
        raise LeftAlone("can't tell how Docker is started on this computer")
    said = unit.stdout
    # One "/path (ignore_errors=yes)" per line; read even while Docker is down.
    for line in files.stdout.splitlines():
        path = line.partition(" (")[0].strip()
        if path:
            try:
                said += "\n" + "\n".join(
                    row for row in Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
                    if not row.lstrip().startswith("#"))
            except FileNotFoundError:
                pass
            except OSError:
                raise LeftAlone("can't tell how Docker is started on this computer") from None
    number = pid.stdout.strip()
    if number.isdigit() and number != "0":
        try:
            said += "\n" + Path(f"/proc/{number}/cmdline").read_bytes().replace(b"\0", b" ").decode(
                errors="replace")
        except OSError:
            pass
    return said


def planned(config: Path) -> dict:
    """The daemon.json to write. Raises LeftAlone when there is none to."""
    if shutil.which("dockerd") is None and not config.parent.is_dir():
        raise LeftAlone("no Docker Engine here")
    if config.is_symlink():
        raise LeftAlone(f"{config} is a link, so it is yours")
    current: object = {}
    if config.exists():
        try:
            text = config.read_text(encoding="utf-8")
            current = json.loads(text) if text.strip() else {}
        except (OSError, UnicodeError, ValueError):
            raise LeftAlone(f"{config} can't be read as JSON") from None
    if not isinstance(current, dict):
        raise LeftAlone(f"{config} isn't a JSON object")
    if current.get("log-driver") == LOG_DRIVER and current.get("log-opts") == LOG_OPTS:
        raise LeftAlone("already in place")
    if "log-driver" in current or "log-opts" in current:
        raise LeftAlone(f"{config} already chooses how containers log")
    if any(flag in docker_start_line() for flag in LOG_FLAGS):
        raise LeftAlone("Docker is started with its own log settings")
    return {**current, "log-driver": LOG_DRIVER, "log-opts": dict(LOG_OPTS)}


def write(config: Path, state_dir: Path, document: dict) -> None:
    """``document`` into ``config`` by rename, the old file kept in
    ``state_dir``. Raises RuntimeError when Docker rejects it."""
    config.parent.mkdir(parents=True, exist_ok=True)
    mode = 0o644
    if config.exists():
        mode = config.stat().st_mode & 0o777
        state_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(config, state_dir / "daemon.json.before")
    fd, name = tempfile.mkstemp(prefix=".daemon.json.", dir=config.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as out:
            # nvidia-ctk's own layout (sorted keys, no final newline), so a
            # later run of gpu-runtime.sh doesn't read it as changed and
            # restart Docker.
            out.write(json.dumps(document, indent=4, sort_keys=True))
            out.flush()
            os.fsync(out.fileno())      # a power cut must not leave it empty
        os.chmod(temp, mode)
        dockerd = shutil.which("dockerd")
        if dockerd:
            done = _run([dockerd, "--validate", "--config-file", str(temp)])
            # An engine older than 23 has no --validate, and some want root
            # even to check (the update and the installer run this as root).
            if (done.returncode != 0 and "unknown flag" not in done.stderr
                    and "root privileges" not in done.stderr):
                raise RuntimeError(f"Docker rejects the new file: {done.stderr.strip()[-300:]}")
        os.replace(temp, config)
    finally:
        temp.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=Path("/etc/docker/daemon.json"))
    parser.add_argument("--state-dir", type=Path, default=Path("/var/lib/domovoi-docker-logs"))
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    try:
        document = planned(args.config)
        if args.check:
            print("docker-log-default: a run would set the default cap")
            return 1
        write(args.config, args.state_dir, document)
    except LeftAlone as why:
        print(f"docker-log-default: left alone: {why}")
        return 0
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
        print(f"docker-log-default: failed: {e}")
        return 1
    print("docker-log-default: set: other containers, a plugin's among them, keep at most 30 MB of log "
          "each once Docker next starts and they are made again")
    return 0


if __name__ == "__main__":
    sys.exit(main())
