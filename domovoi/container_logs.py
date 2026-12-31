"""How much of what a long-running container prints Docker keeps.

Docker's default log file grows for as long as the container exists. The
containers the core makes and leaves running get these ``docker run``
arguments: at most three files of 10 MB each. The compose services say the
same in ``docker-compose.yml``; a box's own default for other containers
(a plugin's) is ``scripts/linux/docker-log-default.py``. A container gets
its log settings when it is made and keeps them until it is made again.
"""

from __future__ import annotations

LOG_MAX_SIZE = "10m"
LOG_MAX_FILES = "3"


def run_args() -> list[str]:
    """The ``docker run`` flags that bound a container's log."""
    return ["--log-driver", "json-file",
            "--log-opt", f"max-size={LOG_MAX_SIZE}", "--log-opt", f"max-file={LOG_MAX_FILES}"]
