"""``python -m domovoi.doc_sandbox``: does the locked-down unit work here?

Run as the service user by scripts/linux/doc-sandbox.sh after it installs the
unit. Exit 0 when a job would be taken and the workers' libraries load
there; otherwise 1, with the reason on one line.
"""

from __future__ import annotations

import asyncio
import sys

from domovoi import doc_sandbox


async def check() -> str:
    if doc_sandbox.socket_path() is None:
        return "its socket is not there"
    try:
        rc = await doc_sandbox.run("check", send={}, receive={}, timeout=90, check=True)
    except asyncio.TimeoutError:
        return "it took too long to answer"
    if rc is None:
        return doc_sandbox.last_why or "it didn't start"
    return "" if rc == 0 else "the libraries it reads documents with don't load there"


def main() -> int:
    why = asyncio.run(check())
    if why:
        print(why)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
