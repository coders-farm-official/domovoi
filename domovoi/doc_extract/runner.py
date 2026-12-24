"""Read a document in its own short-lived process (:mod:`.worker`).

One process per document, with a wall-clock limit and the worker's own
memory and CPU caps: PDFium is native code and the file is somebody
else's, so a document that hangs or crashes the reader costs that one
attachment, not the web process. At most :data:`MAX_PARALLEL` read at
once (one on a small box), so a burst of attachments can't eat the
server's memory.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from domovoi import doc_sandbox
from domovoi.doc_extract import limits

log = logging.getLogger(__name__)

TIMEOUT_SEC = 120.0
MAX_PARALLEL = limits.worker_slots()
#: The largest result read back: the 4,000,000-character text cap
#: (doc_extract.MAX_TEXT_CHARS) as JSON, with room for the markup.
MAX_RESULT_BYTES = 24 * 1024 * 1024



def worker_argv(work: Path) -> list[str]:
    """The worker's command line (a seam: the tests start a stand-in)."""
    return [sys.executable, "-m", "domovoi.doc_extract.worker", str(work)]


class ExtractFailed(Exception):
    """The read refused or failed; ``str()`` is a sentence for people."""


_gates: "dict[int, asyncio.Semaphore]" = {}


def _semaphore() -> asyncio.Semaphore:
    """The gate of the running event loop (one per loop: a semaphore is
    bound to the loop it first waited on)."""
    loop = asyncio.get_running_loop()
    gate = _gates.get(id(loop))
    if gate is None:
        if len(_gates) > 8:
            _gates.clear()
        gate = _gates[id(loop)] = asyncio.Semaphore(MAX_PARALLEL)
    return gate


async def scan_text(path: Path) -> dict[int, str] | None:
    """The scan reader's text for this PDF's exact bytes (V065,
    :func:`domovoi.scan_reader.store.text_by_sha`): a read scan, or a copy
    of one, is searched and read aloud like any document. None when the
    file was never read, or the lookup fails (the PDF reads as before)."""
    try:
        from domovoi.scan_reader import store as scan_store

        sha = await asyncio.to_thread(scan_store.sha256_of, path)
        return await scan_store.text_by_sha(sha)
    except Exception as e:  # noqa: BLE001 — a document reads without it
        log.debug("scan text lookup skipped: %s", type(e).__name__)
        return None


async def extract(path: Path, kind: str, *, timeout: float | None = None,
                  single_pass: int | None = None) -> dict[str, Any]:
    """The extraction of ``path`` (see :func:`domovoi.doc_extract.extract`),
    read by the worker. Raises :class:`ExtractFailed`."""
    timeout = TIMEOUT_SEC if timeout is None else timeout
    # The temporary folder is made once this read's turn has come (review
    # round 2): a read queued behind others has none for the sweep to take.
    async with _semaphore():
        return await _extract_now(path, kind, timeout, single_pass)


async def _run_here(work: Path, timeout: float) -> tuple[int | None, bytes]:
    """The worker as this process's own child, where there is no locked-down
    unit (:mod:`domovoi.doc_sandbox`)."""
    env = doc_sandbox.worker_env()
    # One thread: numpy's OpenBLAS (openpyxl brings it) sets aside memory per
    # processor, more than a small cap holds on a many-core box.
    env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1",
               NUMEXPR_NUM_THREADS="1")
    proc = await asyncio.create_subprocess_exec(
        *worker_argv(work),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE, env=env,
    )
    try:
        _out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    finally:
        # Timed out, or the read was cancelled: the worker never outlives it.
        if proc.returncode is None:
            proc.kill()
            await asyncio.shield(proc.wait())
    return proc.returncode, err


async def _extract_now(path: Path, kind: str, timeout: float, single_pass: int | None) -> dict[str, Any]:
    work = Path(tempfile.mkdtemp(prefix="domovoi-docread-"))
    try:
        request = {"path": str(Path(path).resolve()), "kind": kind, "single_pass": single_pass,
                   "memory_bytes": limits.worker_memory_bytes(), "cpu_seconds": int(timeout)}
        if kind == "pdf":
            scan = await scan_text(Path(path))
            if scan:
                request["scan_text"] = {str(k): v for k, v in scan.items()}
        (work / "request.json").write_text(json.dumps(request), encoding="utf-8")
        out = work / "result.json"
        suffix = Path(path).suffix.lower()
        source = "source" + (suffix if 1 < len(suffix) <= 12 and suffix.isascii() and suffix[1:].isalnum() else "")
        try:
            returncode, err = await doc_sandbox.run(
                "read", send={"request.json": work / "request.json", source: Path(request["path"])},
                bind={"path": source}, receive={"result.json": (out, 2 * MAX_RESULT_BYTES)},
                timeout=timeout), b""
            if returncode is None:
                returncode, err = await _run_here(work, timeout)
        except doc_sandbox.SandboxDown as e:
            raise ExtractFailed(str(e)) from None
        except asyncio.TimeoutError:
            log.warning("document read of %s took over %.0f s; stopped", Path(path).name, timeout)
            raise ExtractFailed("Reading that document took too long, so Domovoi stopped.")
        try:
            if out.stat().st_size > MAX_RESULT_BYTES:
                raise ExtractFailed("That document has more text than Domovoi keeps for a chat.")
            result = json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # The exit code only: the worker's stderr could quote the file.
            log.warning("document read worker exited %s without a result (%d bytes on stderr)",
                        returncode, len(err or b""))
            raise ExtractFailed("That document couldn't be read.")
        if not isinstance(result, dict) or not result.get("ok"):
            if isinstance(result, dict) and result.get("detail"):
                log.info("document read failed: %s", str(result["detail"])[:60])
            raise ExtractFailed(str((result or {}).get("error") or "That document couldn't be read."))
        if not isinstance(result.get("parts"), list):
            raise ExtractFailed("That document couldn't be read.")
        result.pop("ok", None)
        return result
    finally:
        shutil.rmtree(work, ignore_errors=True)
