"""Receipts for one model evaluation: what each external tool or solver did.

A model function that calls an external program, or solves a coupled loop inside itself, records what happened
with ``record(node, ...)``: tool, version, input file, output hash, time, cache hit or miss, iterations,
residual. ``run`` collects the log for one evaluation and returns it with the values, so the viewer can show,
per box, exactly what produced its number.

``cached_run`` is the bridge pattern for external programs: the bridge writes the exact input file, keys a cache folder by the SHA-256 of
(tool version + input text), runs the program only on a cache miss, and returns the parsed result with a
receipt. Same inputs always give the same numbers; a cache hit returns without running the tool. Bridges
must be deterministic (no random modes), or the cache would hide the difference between two runs.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

_LOG = contextvars.ContextVar("model_run_log", default=None)


def start():
    """Open a fresh run log for this context; returns the token for ``finish``."""
    return _LOG.set([])


def record(node, **info):
    """Add one receipt for ``node`` to the open run log (a no-op outside a run)."""
    log = _LOG.get()
    if log is not None:
        log.append({"node": node, **info})


def finish(token):
    """Close the run log and return its receipts."""
    log = _LOG.get() or []
    _LOG.reset(token)
    return log


def cache_root() -> Path:
    """Where bridges cache tool runs: ``$ATOMS_HOME/cache/modelgraph`` (default ``./.atoms``)."""
    home = Path(os.environ.get("ATOMS_HOME") or Path.cwd() / ".atoms")
    return home / "cache" / "modelgraph"


def data_sha256(path) -> str:
    """SHA-256 of an output file's data rows (lines that are not blank and not '#' comments).

    Tools often write their own file path or a timestamp into a header; hashing only the data rows makes
    byte-identical physics output hash the same in any folder."""
    rows = [ln for ln in Path(path).read_text().splitlines() if ln.strip() and not ln.startswith("#")]
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()


def cached_run(tool, version, input_text, argv, read, *, cache_dir=None, timeout=3600):
    """Run an external program on one input file, cached by the SHA-256 of (version + input text).

    tool        name of the program (for the receipt and the cache folder)
    version     the program's version; part of the cache key, so a new version reruns
    input_text  the exact input file the program reads
    argv        function (input_path, output_path) -> command list
    read        function (output_path) -> JSON-serialisable result
    Returns (result, receipt). The receipt says whether the cache was hit or the tool ran, and for how long.
    """
    key = hashlib.sha256((version + "\n" + input_text).encode()).hexdigest()[:20]
    folder = Path(cache_dir or cache_root()) / tool / key
    done = folder / "result.json"
    if done.exists():
        saved = json.loads(done.read_text())
        return saved["result"], {**saved["receipt"], "cache": "hit"}
    folder.mkdir(parents=True, exist_ok=True)
    inp, out = folder / "input.txt", folder / "output.txt"
    inp.write_text(input_text)
    t0 = time.time()
    proc = subprocess.run(argv(inp, out), capture_output=True, text=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # no console window on Windows
    seconds = round(time.time() - t0, 3)
    if proc.returncode != 0 or not out.exists():
        (folder / "stderr.txt").write_text(proc.stdout[-4000:] + "\n" + proc.stderr[-4000:])
        raise RuntimeError(f"{tool} failed (code {proc.returncode}); see {folder / 'stderr.txt'}")
    result = read(out)
    receipt = {"tool": tool, "version": version, "input_file": str(inp), "output_file": str(out),
               "input_sha256": hashlib.sha256(input_text.encode()).hexdigest(),
               "result_sha256": data_sha256(out), "seconds": seconds}
    done.write_text(json.dumps({"result": result, "receipt": receipt}, indent=1))
    return result, {**receipt, "cache": "miss (ran the tool)"}
