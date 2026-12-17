"""Commit gate: a git commit that adds run data nobody recorded is refused.

"Every run is recorded" is only a rule if code enforces it. This gate runs as a git pre-commit hook. It looks at the
staged files, picks the ones that are run data, and refuses the commit when the content that will be committed is not
stored in the evidence database, either as an artifact of a record or as a hashed entry of a recorded manifest.

What is hashed is the staged blob (the bytes in git's index, which is what the commit will contain), not the file in
the working tree, so a file staged with one content and then overwritten on disk is judged by what is staged. One
allowance: when git converts a file while staging it (line endings, clean filters), the blob differs from the bytes
that were recorded. The file then passes only if its working-tree bytes are recorded AND git's own conversion of
those bytes (``git hash-object``) gives exactly the staged blob.

Run data = a staged file with a data suffix (DATA), outside the excluded folders (EXCLUDE, plus the evidence home
itself), that lies in a run folder (NAMED) or in a folder holding three or more data files in git's index. Code, notes
and designs are never run data.

Limits: the hook can be skipped (``git commit --no-verify``) or removed; it is a guard against forgetting, not
against a person who decides to bypass it. With Git LFS the staged blob is a pointer file, so LFS-tracked run data
fails the gate unless the pointer itself is recorded.

To pass: record the run (``record(card, artifacts=...)``), then commit again. Do not skip the hook.

    python -m atoms_os.experiments gate             check the staged files of the repository in the current folder
    python -m atoms_os.experiments install-gate     install it as this repository's pre-commit hook
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path, PurePosixPath

DATA = {".json", ".jsonl", ".npz", ".npy", ".csv", ".gz", ".mat", ".h5", ".hdf5", ".parquet", ".pkl", ".vtu", ".dat",
        ".sqlite"}
NAMED = ("results", "runs", "out", "output", "validate", "sweeps")
EXCLUDE = (".git", "node_modules", "__pycache__", ".venv", "venv", "site-packages", "dist", "build")
MARK = "# atoms-os experiments gate"
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _git(repo, *args, check=True) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="surrogateescape", check=check, creationflags=_NOWIN).stdout


def staged(repo) -> tuple[Path, list[Path]]:
    """(repository top, staged added, copied, modified or type-changed files as absolute paths). Rename detection is
    off, so a renamed file counts as added under its new name and is checked like any other new file."""
    top = Path(_git(repo, "rev-parse", "--show-toplevel").strip())
    names = _git(repo, "diff", "--cached", "--name-only", "-z", "--no-renames", "--diff-filter=ACMT").split("\0")
    return top, [top / n for n in names if n]


def index_blobs(top) -> dict[str, str]:
    """{path relative to the top, '/'-separated: blob id} of every file in git's index (submodules left out)."""
    out = {}
    for entry in _git(top, "ls-files", "-s", "-z").split("\0"):
        if not entry:
            continue
        meta, path = entry.split("\t", 1)
        mode, oid, _stage = meta.split()
        if mode != "160000":
            out[path] = oid
    return out


def is_run_data(p: Path, top: Path, home: Path | None = None, exclude=EXCLUDE, index: dict | None = None) -> bool:
    """Whether a staged file is run data. Folder names are judged relative to the repository top, so a repository
    that itself lives in a folder named 'out' does not turn every file into run data. index: ``index_blobs(top)``;
    when given, the three-files rule counts the data files git's index holds in that folder (what the commit will
    contain), else the files on disk."""
    if p.suffix.lower() not in DATA:
        return False
    if home is not None:
        try:
            p.resolve().relative_to(Path(home).resolve())
            return False                          # the evidence store's own files (records, objects)
        except ValueError:
            pass
    try:
        rel = p.resolve().relative_to(top.resolve())
    except ValueError:
        rel = None
    parts = rel.parent.parts if rel is not None else p.parent.parts
    if any(part in exclude for part in parts):
        return False
    if any(part in NAMED for part in parts):
        return True
    if index is not None and rel is not None:
        folder = PurePosixPath(rel.as_posix()).parent
        return sum(1 for f in index if PurePosixPath(f).parent == folder
                   and PurePosixPath(f).suffix.lower() in DATA) >= 3
    try:
        return sum(1 for f in os.listdir(p.parent) if Path(f).suffix.lower() in DATA) >= 3
    except OSError:
        return False


def recorded_fingerprints(db) -> set[str]:
    """sha256 of every stored artifact and of every manifest entry that gives one. A manifest entry without a sha256
    (a name and a size only) does not count: two different files can share a name and a size. Opens the database
    read-only."""
    shas = set()
    con = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        shas.update(r[0] for r in con.execute("SELECT sha256 FROM artifacts"))
        rows = con.execute("SELECT a.object_path FROM record_artifacts ra JOIN artifacts a ON a.sha256 = ra.sha256 "
                           "WHERE ra.role = 'manifest'").fetchall()
    finally:
        con.close()
    for (op,) in rows:
        f = Path(db).parent / op
        try:
            for m in json.loads(f.read_text(encoding="utf-8")):
                h = str(m.get("sha256", "")).lower()
                if len(h) == 64 and all(c in "0123456789abcdef" for c in h):
                    shas.add(h)
        except (OSError, ValueError, AttributeError):
            continue
    return shas


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def blob_sha256(top, oid: str) -> str:
    """sha256 of a blob's bytes as git stores them, streamed from ``git cat-file``."""
    h = hashlib.sha256()
    proc = subprocess.Popen(["git", "-C", str(top), "cat-file", "blob", oid], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, creationflags=_NOWIN)
    for chunk in iter(lambda: proc.stdout.read(1 << 20), b""):
        h.update(chunk)
    proc.stdout.close()
    if proc.wait() != 0:
        raise RuntimeError(f"git cat-file blob {oid} failed in {top}")
    return h.hexdigest()


def check(repo, db, home=None) -> list[str]:
    """Staged run-data files whose staged content is not recorded. Empty list = the commit may go ahead."""
    top, files = staged(repo)
    index = index_blobs(top)
    home = home if home is not None else Path(db).parent
    data = [p for p in files if is_run_data(p, top, home, index=index)]
    if not data:
        return []
    if not Path(db).is_file():
        return [str(p) for p in data]
    shas = recorded_fingerprints(db)
    bad, converted = [], []
    for p in data:
        oid = index.get(p.relative_to(top).as_posix())
        if oid and blob_sha256(top, oid) in shas:
            continue
        if oid and p.is_file() and sha256(p) in shas:
            converted.append((p, oid))           # recorded bytes on disk: does git stage exactly these bytes?
        else:
            bad.append(p)
    if converted:
        rels = [p.relative_to(top).as_posix() for p, _ in converted]
        clean = _git(top, "hash-object", "--", *rels).split()
        bad += [p for (p, oid), got in zip(converted, clean) if got != oid]
    return sorted(str(p) for p in bad)


def install(repo, python=None) -> tuple[bool, str]:
    """Write the repository's pre-commit hook so that it runs this gate. Returns (installed, message).

    Refuses, and changes nothing, when core.hooksPath is set (git would not run a hook in .git/hooks) or when another
    pre-commit hook exists that this tool did not write: appending to a foreign hook can land after an ``exit 0`` and
    never run. The message gives the line to add by hand. Re-installing over its own hook is allowed."""
    py = Path(python or sys.executable).as_posix()
    line = f'"{py}" -m atoms_os.experiments gate || exit 1'
    hooks_path = _git(repo, "config", "--get", "core.hooksPath", check=False).strip()
    if hooks_path:
        return False, (f"{repo}: core.hooksPath is set ({hooks_path}); kept as it is, gate not installed. "
                       f"Add this line to the pre-commit hook there: {line}")
    common = Path(_git(repo, "rev-parse", "--git-common-dir").strip())
    common = common if common.is_absolute() else (Path(repo) / common).resolve()
    target = common / "hooks" / "pre-commit"
    header = f"#!/bin/sh\n{MARK}: refuse run data that is not recorded\n"
    body = header + line + "\n"
    if target.exists():
        old = target.read_text(encoding="utf-8", errors="replace")
        if not old.startswith(header):
            return False, (f"{target}: another pre-commit hook exists; kept it, gate not installed. "
                           f"Add this line to it yourself: {line}")
        if old == body:
            return True, f"already installed: {target}"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8", newline="\n")
    try:
        target.chmod(0o755)
    except OSError:
        pass
    return True, f"installed {target}"


def report(bad) -> str:
    return ("experiments gate: this commit adds run data that is not recorded in the evidence store:\n"
            + "".join(f"  - {b}\n" for b in bad)
            + "Record it first (record(card, artifacts=...)), then commit again.")
