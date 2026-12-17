"""Append-only evidence store: SQLite catalogue, content-addressed raw files, one JSON file per record.

- SQLite triggers refuse every UPDATE and DELETE. They stop accidental rewrites through the database, not someone
  who drops the triggers; the record files' fingerprints make such edits detectable (``records.check()``).
- A record's id is derived from its content and the record it supersedes. The content fingerprint is the sha256 of
  one canonical JSON list (``fingerprint()``) of every stored field except the storage time: kind, label, variant,
  outcome, origin, payload and provenance text, and the metrics, claims and attached files, each sorted. The record
  file holds the same fields, so ``records.check()`` recomputes the fingerprint and the id from the file itself.
  Adding the same record twice returns the same id (idempotent); a different record for the same origin and kind
  supersedes the previous latest one, which stays. The ``latest_records`` view shows only the heads of these chains.
- Attached files are copied once to ``objects/<sha256>`` with exclusive creation, so an existing object is never
  truncated or overwritten. ``verify()`` re-hashes every object.
- Every record is also written as ``records/<id[:2]>/<id>.json`` (see ``records.py``). The files are the source of
  truth that git can merge; the database is a catalogue that ``records.rebuild()`` recreates from them.

Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .project import DEFAULT_KINDS

KINDS = DEFAULT_KINDS


def encode(value) -> str:
    """Canonical JSON: sorted keys, no NaN, compact. The fingerprint of a record is the sha256 of this text."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(doc: dict) -> str:
    """sha256 of a record's content, from the fields a record file holds (see ``records.from_db``): kind, label,
    variant, outcome, origin, the stored payload and provenance text, and the metrics, claims and artifacts, each
    sorted so the order they were given in does not matter. Encoded as one canonical JSON list, so no text can move
    from one field to the next and None differs from "". The storage time (imported_at) is not part of it."""
    metrics = sorted([m["name"], float(m["value"]), m["unit"], m["conditions"]] for m in doc["metrics"])
    claims = sorted([c["subject"], c["property"], c["value_json"], c["unit"], c["status"], c["conditions"], c["source"]]
                    for c in doc["claims"])
    artifacts = sorted([a["role"], a["sha256"], int(a["bytes"]), a["original_path"]] for a in doc["artifacts"])
    return digest(encode(["atoms-record-v1", doc["kind"], doc["label"], doc["variant"], doc["outcome"], doc["origin"],
                          doc["payload_text"], doc["provenance_text"], metrics, claims, artifacts]).encode())


def record_id(fp: str, supersedes: str | None) -> str:
    """A record's id: sha256 of the canonical JSON list [fingerprint, id of the record it supersedes or None]."""
    return digest(encode([fp, supersedes]).encode())


SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT OR IGNORE INTO meta VALUES('schema_version','1');
CREATE TABLE IF NOT EXISTS records(
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, label TEXT NOT NULL, variant TEXT NOT NULL, outcome TEXT NOT NULL,
 origin TEXT NOT NULL, imported_at TEXT NOT NULL, supersedes TEXT REFERENCES records(id),
 payload TEXT NOT NULL CHECK(json_valid(payload)), provenance TEXT NOT NULL CHECK(json_valid(provenance)));
CREATE INDEX IF NOT EXISTS records_filter ON records(kind, variant, outcome);
CREATE INDEX IF NOT EXISTS records_origin ON records(origin);
CREATE TABLE IF NOT EXISTS artifacts(
 sha256 TEXT PRIMARY KEY, bytes INTEGER NOT NULL CHECK(bytes>=0), object_path TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS fingerprints(record_id TEXT PRIMARY KEY REFERENCES records(id), fingerprint TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS record_artifacts(
 record_id TEXT NOT NULL REFERENCES records(id), sha256 TEXT NOT NULL REFERENCES artifacts(sha256),
 role TEXT NOT NULL, original_path TEXT NOT NULL, PRIMARY KEY(record_id, sha256, role));
CREATE TABLE IF NOT EXISTS metrics(
 record_id TEXT NOT NULL REFERENCES records(id), name TEXT NOT NULL, value REAL NOT NULL,
 unit TEXT NOT NULL, conditions TEXT NOT NULL, PRIMARY KEY(record_id, name));
CREATE TABLE IF NOT EXISTS claims(
 record_id TEXT NOT NULL REFERENCES records(id), subject TEXT NOT NULL, property TEXT NOT NULL,
 value_json TEXT NOT NULL CHECK(json_valid(value_json)), unit TEXT NOT NULL,
 status TEXT NOT NULL, conditions TEXT NOT NULL, source TEXT NOT NULL,
 PRIMARY KEY(record_id, subject, property));
CREATE VIEW IF NOT EXISTS latest_records AS SELECT r.* FROM records r
 WHERE NOT EXISTS(SELECT 1 FROM records newer WHERE newer.supersedes = r.id);
"""

TABLES = ("records", "fingerprints", "artifacts", "record_artifacts", "metrics", "claims")


class Archive:
    """The evidence store at ``file``. ``objects='auto'`` keeps raw files in ``objects/`` next to the database;
    ``objects=None`` makes a catalogue that stores no files (used by ``records.rebuild``)."""

    def __init__(self, file, objects="auto", kinds=KINDS):
        self.file = Path(file).resolve()
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.records = self.file.parent / "records"
        self.kinds = tuple(kinds)
        if objects == "auto":
            objects = self.file.parent / "objects"
        self.objects = Path(objects) if objects else None
        if self.objects:
            self.objects.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.file, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        for table in TABLES:
            for action in ("UPDATE", "DELETE"):
                self.db.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} BEFORE {action} ON {table} "
                                "BEGIN SELECT RAISE(ABORT, 'archive is append-only'); END")
        self.db.commit()

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _store(self, path: Path) -> tuple[str, int]:
        data = path.read_bytes()          # fail loudly rather than claim that missing raw data was archived
        sha = digest(data)
        if self.objects is None:
            raise ValueError("this archive stores no files (a catalogue rebuild)")
        dest = self.objects / sha
        if dest.exists():
            if digest(dest.read_bytes()) != sha:
                raise ValueError("archived object is corrupted: " + sha)
        else:
            try:
                with dest.open("xb") as f:       # exclusive create: an existing object is never truncated
                    f.write(data)
            except FileExistsError:
                if digest(dest.read_bytes()) != sha:
                    raise ValueError("concurrent object conflict: " + sha) from None
        return sha, len(data)

    def add(self, kind, label, payload, *, origin, variant="", outcome="unreviewed", provenance=None, metrics=(),
            claims=(), artifacts=()):
        """Add one record and return its id.

        metrics: [(name, value, unit, conditions)]; values must be finite numbers.
        claims: [(subject, property, value, unit, status, conditions, source)].
        artifacts: [(role, path)]; each file is copied into objects/ and linked to the record.
        """
        if kind not in self.kinds:
            raise ValueError(f"unknown record kind {kind!r}; this archive accepts {self.kinds}")
        prov = provenance or {}
        metrics = [(name, value, unit, conditions) for name, value, unit, conditions in metrics]
        for name, value, _unit, _cond in metrics:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError("metric must be a finite number: " + name)
        metrics = sorted((name, float(value), unit, conditions) for name, value, unit, conditions in metrics)
        claims = sorted((subject, prop, encode(value), unit, status, conditions, source)
                        for subject, prop, value, unit, status, conditions, source in claims)
        objects = []
        for role, raw in artifacts:
            path = Path(raw)
            sha, size = self._store(path)
            objects.append((str(role), sha, size, path.name))
        objects.sort()
        payload_text, prov_text = encode(payload), encode(prov)
        fp = fingerprint({"kind": kind, "label": label, "variant": variant, "outcome": outcome, "origin": origin,
                          "payload_text": payload_text, "provenance_text": prov_text,
                          "metrics": [dict(zip(("name", "value", "unit", "conditions"), m)) for m in metrics],
                          "claims": [dict(zip(("subject", "property", "value_json", "unit", "status", "conditions",
                                                "source"), c)) for c in claims],
                          "artifacts": [{"role": r, "sha256": h, "bytes": b, "original_path": o}
                                        for r, h, b, o in objects]})
        from .records import from_db, import_missing, path_of, write
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            # Records that arrived as files (a git pull) join the database first, so a new record supersedes the
            # true latest one instead of forking the chain.
            import_missing(self.db, self.records)
            previous = self.db.execute("SELECT id FROM latest_records WHERE origin=? AND kind=? "
                                       "ORDER BY imported_at DESC LIMIT 1", (origin, kind)).fetchone()
            prev_id = previous["id"] if previous else None
            prev_fp = self.db.execute("SELECT fingerprint FROM fingerprints WHERE record_id=?", (prev_id,)).fetchone()
            if previous and prev_fp and prev_fp[0] == fp:
                if not path_of(prev_id, self.records).exists():
                    write(from_db(self.db, prev_id), self.records)       # a lost record file is written again
                return prev_id
            rid = record_id(fp, prev_id)
            self.db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (rid, kind, label, variant, outcome, origin, datetime.now(timezone.utc).isoformat(),
                             prev_id, payload_text, prov_text))
            self.db.execute("INSERT INTO fingerprints VALUES(?,?)", (rid, fp))
            for name, value, unit, conditions in metrics:
                self.db.execute("INSERT INTO metrics VALUES(?,?,?,?,?)", (rid, name, value, unit, conditions))
            for row in claims:
                self.db.execute("INSERT INTO claims VALUES(?,?,?,?,?,?,?,?)", (rid, *row))
            for role, sha, size, original in objects:
                self.db.execute("INSERT OR IGNORE INTO artifacts VALUES(?,?,?)", (sha, size, "objects/" + sha))
                self.db.execute("INSERT INTO record_artifacts VALUES(?,?,?,?)", (rid, sha, role, original))
            # The file is written before the transaction commits: if writing fails the record is rolled back, so a
            # record never exists only in one machine's database.
            write(from_db(self.db, rid), self.records)
        return rid

    def backup(self, destination):
        with closing(sqlite3.connect(destination)) as target:
            self.db.backup(target)

    def verify(self) -> list[str]:
        """Integrity check, foreign keys, and every object re-hashed. Empty list = healthy."""
        errors = []
        if [r[0] for r in self.db.execute("PRAGMA integrity_check").fetchall()] != ["ok"]:
            errors.append("SQLite integrity check failed")
        errors += ["foreign-key failure: " + str(tuple(r)) for r in self.db.execute("PRAGMA foreign_key_check")]
        for r in self.db.execute("SELECT * FROM artifacts"):
            p = self.file.parent / r["object_path"]
            if not p.is_file() or p.stat().st_size != r["bytes"] or digest(p.read_bytes()) != r["sha256"]:
                errors.append("object missing or modified: " + r["sha256"])
        return errors
