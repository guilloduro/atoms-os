"""Append-only, hash-chained event ledger on SQLite.

Every engineering fact worth keeping (a run, a check, a build, a push, a review) is one event in a single ordered
stream. Integrity comes from two mechanisms:

* SQLite triggers refuse UPDATE and DELETE on the ``events`` table, so history cannot be edited through SQL by mistake.
* Each event stores a hash over the previous event's hash and all of its own fields (see "Hash encoding" below).
  Changing any stored field, or removing a row in the middle by other means, breaks the chain from that point, and
  :func:`verify` reports where.

This is tamper-evident, not tamper-proof. Someone with write access to the file can rebuild the whole chain, and
removing the newest events (cutting the tail) leaves a chain that still checks out. Both are detectable only against
an anchor kept somewhere else: :func:`anchor` returns the event count and head hash (optionally appending them to a
file), and ``verify(expected_head=..., expected_count=...)`` compares the ledger with it. Where the anchor is kept (a
commit, a ticket, another machine) is up to you; an anchor stored next to the ledger protects nothing.

Hash encoding (``HASH_VERSION = 2``)::

    hash = sha256(json.dumps([2, prev_hash, time, actor, action, subject, summary, verdict, metrics, artifacts,
                              detail, source_key, recorded],
                             ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8"))

The fields are a JSON array, so ``None`` and ``""`` differ and text cannot move from one field to the next without
changing the hash. The version is the first element and is also stored in the ``ledger_meta`` table. Version 1
(fields joined with ``"|"``) is not supported: :func:`emit` refuses to append to such a ledger and :func:`verify`
reports it.

Imports are idempotent: an event may carry a ``source_key`` (for example ``"push:<repo>:<ref>:<sha>"``). A second
``emit`` with the same key records nothing and returns ``None``, so importers can be re-run safely.

Each emitted event is also appended to a JSON Lines mirror next to the database (``ledger.jsonl``), which is easy to
read, grep or diff. The SQLite file stays the source of truth.

Times written by the ledger are UTC (ISO 8601 with ``+00:00``). A ``time`` passed to :func:`emit` is stored as given.

Location (one rule, shared with the hooks in ``atoms_os.gates``): the ``db`` argument, else the environment variable
``ATOMS_LEDGER_DB``, else ``$CLAUDE_PROJECT_DIR/.atoms/ledger.sqlite`` when ``CLAUDE_PROJECT_DIR`` is set, else
``.atoms/ledger.sqlite`` under the current working directory.

Public API (kept small because other modules import it)::

    emit(actor, action, subject, summary, ...) -> int | None
    events(limit=None, db=None) -> list[dict]
    verify(db=None, expected_head=None, expected_count=None) -> (ok: bool, n_valid: int)
    audit(db=None, expected_head=None, expected_count=None) -> dict with "findings"
    anchor(db=None, out=None) -> {"hash_version", "count", "head", "time"}
    file_digest(path, root=None) -> dict
    default_db() -> Path

Command line::

    python -m atoms_os.ledger verify [--db PATH] [--anchor FILE | --expect-head HASH --expect-count N]
    python -m atoms_os.ledger anchor [--db PATH] [--out FILE]
    python -m atoms_os.ledger tail [N] [--db PATH]
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Iterable

ENV_DB = "ATOMS_LEDGER_DB"
GENESIS = "genesis"
HASH_VERSION = 2
FIELDS = ("time", "actor", "action", "subject", "summary", "verdict", "metrics", "artifacts", "detail", "source_key")
TRIGGERS = ("ledger_no_update", "ledger_no_delete")

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT NOT NULL, actor TEXT NOT NULL,
  action TEXT NOT NULL, subject TEXT NOT NULL, summary TEXT NOT NULL, verdict TEXT, metrics TEXT, artifacts TEXT,
  detail TEXT, source_key TEXT UNIQUE, recorded TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ledger_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS ledger_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'the ledger is append-only'); END;
CREATE TRIGGER IF NOT EXISTS ledger_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT, 'the ledger is append-only'); END;
"""


def default_db() -> Path:
    """The ledger path used when no ``db`` argument is given: ``ATOMS_LEDGER_DB``, else
    ``$CLAUDE_PROJECT_DIR/.atoms/ledger.sqlite``, else ``./.atoms/ledger.sqlite``."""
    if os.environ.get(ENV_DB):
        return Path(os.environ[ENV_DB])
    base = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    return Path(base) / ".atoms" / "ledger.sqlite"


def _path(db) -> Path:
    return Path(db) if db else default_db()


def _writer(db) -> sqlite3.Connection:
    path = _path(db)
    path.parent.mkdir(parents=True, exist_ok=True)
    # isolation_level=None: transactions are opened explicitly (BEGIN IMMEDIATE in emit).
    con = sqlite3.connect(path, timeout=10, isolation_level=None)
    con.executescript(SCHEMA)
    return con


def _reader(db) -> sqlite3.Connection:
    """A read-only connection: reading or verifying never changes the file (no schema, no triggers recreated)."""
    return sqlite3.connect(f"{_path(db).resolve().as_uri()}?mode=ro", uri=True, timeout=10)


def _names(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'trigger')")}


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _hash(prev: str, values: Iterable[str | None]) -> str:
    """sha256 over the canonical JSON array ``[HASH_VERSION, prev, *values]``."""
    payload = json.dumps([HASH_VERSION, prev, *values], ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def file_digest(path, root=None) -> dict:
    """A short, stable reference to a file: a path, a 16-hex-digit sha256 prefix and its size.

    The path is stored relative to ``root`` (default: the current working directory); a relative ``path`` is taken
    relative to ``root``. A file outside ``root`` is stored by its file name only, so no absolute local path enters
    the ledger. Missing files get ``None`` for hash and size, so a reference to a deleted file is still recordable."""
    r = Path(root).resolve() if root is not None else Path.cwd().resolve()
    p = Path(path)
    if not p.is_absolute():
        p = r / p
    rp = p.resolve()
    shown = rp.relative_to(r).as_posix() if (rp == r or r in rp.parents) else rp.name
    exists = rp.is_file()
    return {"path": shown,
            "sha256": hashlib.sha256(rp.read_bytes()).hexdigest()[:16] if exists else None,
            "bytes": rp.stat().st_size if exists else None}


def _check_version(con) -> None:
    """Inside the write transaction: stamp a new ledger with HASH_VERSION, refuse one written with another."""
    row = con.execute("SELECT value FROM ledger_meta WHERE key='hash_version'").fetchone()
    if row is None:
        if con.execute("SELECT 1 FROM events LIMIT 1").fetchone():
            raise RuntimeError(f"this ledger was written with hash version 1 (no hash_version recorded); this "
                               f"atoms-os writes version {HASH_VERSION}. Start a new ledger file.")
        con.execute("INSERT INTO ledger_meta (key, value) VALUES ('hash_version', ?)", (str(HASH_VERSION),))
    elif row[0] != str(HASH_VERSION):
        raise RuntimeError(f"this ledger uses hash version {row[0]}; this atoms-os writes version {HASH_VERSION}")


def emit(actor: str, action: str, subject: str, summary: str, verdict: str | None = None,
         metrics: dict | None = None, artifacts: Iterable[Any] = (), detail: dict | None = None,
         source_key: str | None = None, time: str | None = None, db=None, root=None, mirror: bool = True) -> int | None:
    """Append one event and return its sequence number, or ``None`` if ``source_key`` was already recorded.

    actor      who or what produced the event (a tool, an agent role, a person's role)
    action     a short verb or category: run, check, push, review, ...
    subject    what the event is about (a part, a model, a repository and branch)
    summary    one line a person can read
    verdict    optional outcome, e.g. PASS / FAIL / WARN
    metrics    small dict of numbers worth plotting later
    artifacts  file paths (digested with :func:`file_digest`, relative to ``root``) or ready-made dicts
    detail     any other JSON-serialisable context
    source_key idempotency key; a repeated key is ignored
    time       when it happened (ISO 8601, stored as given); defaults to now in UTC. ``recorded`` is always the
               write time in UTC.
    """
    time = time or _now()
    base = Path(root) if root else Path.cwd()
    arts = [a if isinstance(a, dict) else file_digest(a, root=base) for a in artifacts]
    vals = [time, actor, action, subject, summary, verdict, json.dumps(metrics or {}, sort_keys=True),
            json.dumps(arts, sort_keys=True), json.dumps(detail or {}, sort_keys=True), source_key]
    con = _writer(db)
    try:
        # One writer at a time: reading the previous hash and inserting must be atomic, or two concurrent
        # writers would both chain onto the same predecessor.
        con.execute("BEGIN IMMEDIATE")
        _check_version(con)
        if source_key and con.execute("SELECT 1 FROM events WHERE source_key=?", (source_key,)).fetchone():
            con.execute("ROLLBACK")
            return None
        prev = (con.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone() or [GENESIS])[0]
        recorded = _now()
        h = _hash(prev, vals + [recorded])
        cur = con.execute(f"INSERT INTO events ({','.join(FIELDS)}, recorded, prev_hash, hash) "
                          f"VALUES ({','.join('?' * 13)})", vals + [recorded, prev, h])
        con.execute("COMMIT")
        seq = cur.lastrowid
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()
    if mirror:
        row = dict(zip(FIELDS, vals), seq=seq, recorded=recorded, prev_hash=prev, hash=h)
        with open(_path(db).with_suffix(".jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return seq


def events(limit: int | None = None, db=None) -> list[dict]:
    """All events in sequence (write) order, with metrics/artifacts/detail decoded. ``limit`` keeps the first N.
    Opens the file read-only; a ledger that does not exist yet reads as empty and is not created."""
    if not _path(db).exists():
        return []
    con = _reader(db)
    con.row_factory = sqlite3.Row
    try:
        if "events" not in _names(con):
            return []
        q = "SELECT * FROM events ORDER BY seq" + (f" LIMIT {int(limit)}" if limit else "")
        rows = [dict(r) for r in con.execute(q)]
    finally:
        con.close()
    for r in rows:
        for k in ("metrics", "artifacts", "detail"):
            r[k] = json.loads(r[k] or "null")
    return rows


def audit(db=None, expected_head: str | None = None, expected_count: int | None = None) -> dict:
    """Check the ledger read-only and list every problem found.

    Returns ``{"ok", "valid", "count", "head", "hash_version", "findings"}``: ``valid`` is the number of events that
    check out before the first broken one, ``count`` the number of rows, ``head`` the hash of the last valid event.
    Findings: a broken chain, an unsupported hash version, a removed append-only trigger, and, when an anchor is
    given, fewer events than ``expected_count`` (tail truncation) or an event ``expected_count`` whose hash is not
    ``expected_head`` (history rewritten). With only ``expected_head``, the head must appear somewhere in the chain.
    Without an anchor, a cut tail cannot be detected."""
    findings: list[str] = []
    report = {"ok": True, "valid": 0, "count": 0, "head": None, "hash_version": None, "findings": findings}
    expects_events = bool(expected_count) or expected_head is not None
    names: set[str] = set()
    con = _reader(db) if _path(db).exists() else None
    try:
        if con is not None:
            names = _names(con)
        if "events" not in names:
            if expects_events:
                findings.append("truncated: the ledger has no events but the anchor expects some")
            report["ok"] = not findings
            return report
        count = con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        report["count"] = count
        for t in TRIGGERS:
            if t not in names:
                findings.append(f"trigger {t} is missing: the append-only guard was removed")
        version = None
        if "ledger_meta" in names:
            row = con.execute("SELECT value FROM ledger_meta WHERE key='hash_version'").fetchone()
            version = row[0] if row else None
        report["hash_version"] = version
        if count and version != str(HASH_VERSION):
            findings.append(f"hash version {version or '1 (not recorded)'} is not supported; this atoms-os checks "
                            f"version {HASH_VERSION}")
            report["ok"] = False
            return report
        prev, hashes, broken = GENESIS, [], False
        for row in con.execute(f"SELECT {','.join(FIELDS)}, recorded, prev_hash, hash, seq FROM events ORDER BY seq"):
            vals, recorded, p, h, seq = list(row[:10]), row[10], row[11], row[12], row[13]
            if p != prev or _hash(prev, vals + [recorded]) != h:
                findings.append(f"hash chain broken at event {len(hashes) + 1} (seq {seq}): its stored hashes do "
                                f"not match its content or its predecessor")
                broken = True
                break
            prev = h
            hashes.append(h)
    finally:
        if con is not None:
            con.close()
    report["valid"], report["head"] = len(hashes), (hashes[-1] if hashes else None)
    if expected_count is not None and count < expected_count:
        findings.append(f"truncated: the ledger has {count} events, the anchor expects at least {expected_count}")
    elif not broken and expected_head is not None:
        if expected_count is not None:
            if expected_count < 1 or hashes[expected_count - 1] != expected_head:
                findings.append(f"event {expected_count} does not have the anchored head hash: history was "
                                f"rewritten, or truncated and appended to")
        elif expected_head not in hashes:
            findings.append("the anchored head hash is not in the chain: the ledger was truncated or rebuilt")
    report["ok"] = not findings
    return report


def verify(db=None, expected_head: str | None = None, expected_count: int | None = None) -> tuple[bool, int]:
    """Recompute the chain in sequence order, read-only. Returns ``(ok, n)``: ``ok`` is False when :func:`audit`
    finds anything (a broken chain, a removed trigger, an unsupported hash version, or a mismatch with the anchor),
    ``n`` is the number of valid events before the first broken one. A missing ledger is ``(True, 0)`` unless an
    anchor expects events. Use :func:`audit` for the list of findings."""
    r = audit(db, expected_head=expected_head, expected_count=expected_count)
    return r["ok"], r["valid"]


def anchor(db=None, out=None) -> dict:
    """The current head of a verified ledger: ``{"hash_version", "count", "head", "time"}`` (time in UTC).

    Keep it somewhere the ledger's writers cannot change (a commit message, a ticket, another machine): later,
    ``verify(expected_head=a["head"], expected_count=a["count"])`` detects a cut tail or a rebuilt chain. With
    ``out`` the anchor is also appended as one JSON line to that file. Raises ``ValueError`` if the ledger does not
    verify, so a broken chain is never anchored."""
    r = audit(db)
    if not r["ok"]:
        raise ValueError("ledger does not verify, not anchoring it: " + "; ".join(r["findings"]))
    a = {"hash_version": HASH_VERSION, "count": r["valid"], "head": r["head"], "time": _now()}
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(a, sort_keys=True) + "\n")
    return a


def load_anchor(path) -> dict:
    """The last anchor written to a JSON Lines anchor file."""
    lines = [line for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines:
        raise ValueError(f"no anchor in {path}")
    return json.loads(lines[-1])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atoms_os.ledger", description="Inspect the atoms-os event ledger.")
    ap.add_argument("command", choices=("verify", "anchor", "tail"))
    ap.add_argument("n", nargs="?", type=int, default=15, help="number of events for tail (default 15)")
    ap.add_argument("--db", help=f"ledger file (default: ${ENV_DB}, else $CLAUDE_PROJECT_DIR/.atoms/ledger.sqlite, "
                                 f"else ./.atoms/ledger.sqlite)")
    ap.add_argument("--anchor", help="verify: compare with the last anchor in this JSON Lines file")
    ap.add_argument("--expect-head", help="verify: anchored head hash")
    ap.add_argument("--expect-count", type=int, help="verify: anchored event count")
    ap.add_argument("--out", help="anchor: also append the anchor to this JSON Lines file")
    a = ap.parse_args(argv)
    if a.command == "verify":
        head, count = a.expect_head, a.expect_count
        if a.anchor:
            saved = load_anchor(a.anchor)
            head, count = saved.get("head"), saved.get("count")
        r = audit(a.db, expected_head=head, expected_count=count)
        chain_broken = any(f.startswith("hash chain broken") for f in r["findings"])
        state = f"BROKEN at event {r['valid'] + 1}" if chain_broken else "OK"
        print(f"hash chain {state} ({r['valid']} valid events) in {_path(a.db)}")
        for f in r["findings"]:
            print("finding:", f)
        return 0 if r["ok"] else 1
    if a.command == "anchor":
        try:
            print(json.dumps(anchor(a.db, out=a.out), sort_keys=True))
        except ValueError as e:
            print(e, file=sys.stderr)
            return 1
        return 0
    for e in events(db=a.db)[-a.n:]:
        print(e["time"], e["actor"], e["action"], e["subject"], "|", e["summary"][:90], "|", e["verdict"] or "")
    return 0


if __name__ == "__main__":
    sys.exit(main())
