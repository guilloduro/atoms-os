"""Records as files: the git-mergeable source of truth behind the evidence catalogue.

A SQLite file is binary and git cannot merge it; two people who each add records would fork it. So every record is
also one small JSON file, ``records/<id[:2]>/<id>.json``, written by ``Archive.add()`` when the record is made. Two
people adding records never touch the same file. The database is a local catalogue rebuilt from the files.

A record file holds the database row with payload and provenance (as JSON when the stored text is in canonical
encoding, otherwise as the exact text), its fingerprint, metrics, claims and the artifacts it names (sha256, bytes,
role, original file name). The artifacts themselves live in the object folder.

The fingerprint covers every field of the file except ``imported_at`` (see ``archive.fingerprint``), and the id is
derived from the fingerprint and the id the record supersedes. ``check()`` recomputes both from the file content, and
``insert()`` (used by ``rebuild()`` and by the import of pulled files) refuses a file that does not match. This makes
an edited file detectable; it does not stop someone who edits a file and also recomputes its fingerprint, its id and
the ids of every later record in the chain. Git history is the record of who changed what.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import uuid
from pathlib import Path

from .archive import Archive, encode, fingerprint, record_id

COLUMNS = ("id", "kind", "label", "variant", "outcome", "origin", "imported_at", "supersedes")


def path_of(rid: str, root) -> Path:
    return Path(root) / rid[:2] / f"{rid}.json"


def _field(raw: str) -> dict:
    """payload / provenance as JSON when the canonical encoding gives back the same text, else the text itself."""
    value = json.loads(raw)
    return {"json": value} if encode(value) == raw else {"text": raw}


def _raw(field: dict) -> str:
    return encode(field["json"]) if "json" in field else field["text"]


def content_fingerprint(d: dict) -> str:
    """The fingerprint recomputed from a record file's own content."""
    return fingerprint({**d, "payload_text": _raw(d["payload"]), "provenance_text": _raw(d["provenance"])})


def verify_doc(d: dict) -> list[str]:
    """Problems with one record file's integrity: no fingerprint, content that does not give its fingerprint, or an
    id that does not follow from the fingerprint and the record it supersedes. Empty list = consistent."""
    rid = str(d.get("id", ""))[:12]
    if not d.get("fingerprint"):
        return [f"{rid}: has no fingerprint, so its content cannot be checked"]
    try:
        fp = content_fingerprint(d)
    except (KeyError, TypeError, ValueError) as e:
        return [f"{rid}: record file is missing fields or has wrong types ({type(e).__name__}: {e})"]
    out = []
    if fp != d["fingerprint"]:
        out.append(f"{rid}: content does not match its fingerprint (edited by hand?); restore it from git")
    if record_id(d["fingerprint"], d["supersedes"]) != d["id"]:
        out.append(f"{rid}: its id does not match its fingerprint and the record it supersedes (edited by hand?)")
    return out


def from_db(db: sqlite3.Connection, rid: str) -> dict:
    db.row_factory = sqlite3.Row
    r = db.execute("SELECT * FROM records WHERE id=?", (rid,)).fetchone()
    fp = db.execute("SELECT fingerprint FROM fingerprints WHERE record_id=?", (rid,)).fetchone()
    doc = {c: r[c] for c in COLUMNS}
    doc["payload"], doc["provenance"] = _field(r["payload"]), _field(r["provenance"])
    doc["fingerprint"] = fp[0] if fp else None
    doc["metrics"] = [dict(m) for m in db.execute(
        "SELECT name, value, unit, conditions FROM metrics WHERE record_id=? ORDER BY name", (rid,))]
    doc["claims"] = [dict(c) for c in db.execute(
        "SELECT subject, property, value_json, unit, status, conditions, source FROM claims WHERE record_id=? "
        "ORDER BY subject, property", (rid,))]
    doc["artifacts"] = [dict(a) for a in db.execute(
        "SELECT ra.sha256, a.bytes, ra.role, ra.original_path FROM record_artifacts ra "
        "JOIN artifacts a ON a.sha256 = ra.sha256 WHERE ra.record_id=? "
        "ORDER BY ra.role, ra.sha256, ra.original_path", (rid,))]
    return doc


def _same_record(a: dict, b: dict) -> bool:
    """Same record: the id comes from the content and the record it supersedes, so two machines that made the same
    record agree on everything except the moment each stored it (imported_at)."""
    return {k: v for k, v in a.items() if k != "imported_at"} == {k: v for k, v in b.items() if k != "imported_at"}


def write(doc: dict, root) -> Path:
    """Write the record file atomically (temporary file, then rename). An existing file of the same record is kept;
    a file with other content under the same id is refused."""
    p = path_of(doc["id"], root)
    if p.exists():
        try:
            old = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            old = None                                      # a damaged file is replaced by the good one
        if old is not None:
            if not _same_record(old, doc):
                raise ValueError(f"record {doc['id']} already exists with different content: {p}")
            return p
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, p)
    return p


def export(dbs, root) -> dict:
    """Write record files for every record of one or more databases (a union by id). The same id with different
    content in two copies is a conflict: reported, not written."""
    seen, conflicts, per_copy = {}, [], {}
    for f in dbs:
        db = sqlite3.connect(Path(f).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            ids = [r[0] for r in db.execute("SELECT id FROM records")]
            per_copy[str(f)] = len(ids)
            for rid in ids:
                doc = from_db(db, rid)
                if rid in seen and seen[rid] != doc:
                    conflicts.append(rid)
                    continue
                seen[rid] = doc
        finally:
            db.close()
    for doc in seen.values():
        write(doc, root)
    return {"copies": per_copy, "records": len(seen), "conflicts": conflicts}


def read(p) -> dict:
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except ValueError as e:
        raise ValueError(f"record file {p} is not valid JSON ({e}); restore it from git: git checkout -- {p}") from None


def load_all(root) -> list[dict]:
    return [read(p) for p in sorted(Path(root).glob("*/*.json"))]


def from_git(repo, records_dir: str, ref: str = "HEAD") -> list[dict]:
    """Every record file as commit ``ref`` has it, read straight from git in one stream (no files written).
    records_dir: the records folder relative to the repository top, e.g. '.atoms/records'."""
    nl = "\n"
    listing = subprocess.run(["git", "-C", str(repo), "ls-tree", "-r", ref, records_dir], capture_output=True,
                             text=True, check=True).stdout.splitlines()
    shas = [line.split()[2] for line in listing if line.strip() and line.endswith(".json")]
    if not shas:
        return []
    out = subprocess.run(["git", "-C", str(repo), "cat-file", "--batch"], input=(nl.join(shas) + nl).encode(),
                         capture_output=True, check=True).stdout
    docs, i = [], 0
    for _ in shas:
        header_end = out.index(nl.encode(), i)
        size = int(out[i:header_end].split()[2])
        docs.append(json.loads(out[header_end + 1:header_end + 1 + size].decode("utf-8")))
        i = header_end + 1 + size + 1
    return docs


def _ordered(docs: list[dict], known=frozenset()) -> list[dict]:
    """Every record after the one it supersedes (the foreign key), then by time. known: ids already in the database.
    A chain that loops back on itself is refused (it would have no first record)."""
    by_id = {d["id"]: d for d in docs}
    done, out = set(known), []
    for d in sorted(docs, key=lambda d: (d["imported_at"], d["id"])):
        chain, seen = [], set()
        while d and d["id"] not in done:
            if d["id"] in seen:
                raise ValueError(f"records supersede each other in a loop (at {d['id'][:12]}): fix the record files")
            seen.add(d["id"])
            chain.append(d)
            d = by_id.get(d["supersedes"]) if d["supersedes"] else None
        for c in reversed(chain):
            done.add(c["id"])
            out.append(c)
    return out


def insert(db: sqlite3.Connection, d: dict):
    """One record's rows, exactly as its file has them. A file whose content does not match its fingerprint and id is
    refused, so an edited file never enters the catalogue."""
    bad = verify_doc(d)
    if bad:
        raise ValueError("refused record file: " + "; ".join(bad))
    if d["supersedes"] and not db.execute("SELECT 1 FROM records WHERE id=?", (d["supersedes"],)).fetchone():
        raise ValueError(f"record {d['id']} supersedes {d['supersedes']}, which has no record file")
    db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?,?)",
               (*[d[c] for c in COLUMNS], _raw(d["payload"]), _raw(d["provenance"])))
    db.execute("INSERT INTO fingerprints VALUES(?,?)", (d["id"], d["fingerprint"]))
    for m in d["metrics"]:
        db.execute("INSERT INTO metrics VALUES(?,?,?,?,?)", (d["id"], m["name"], m["value"], m["unit"], m["conditions"]))
    for c in d["claims"]:
        db.execute("INSERT INTO claims VALUES(?,?,?,?,?,?,?,?)", (d["id"], c["subject"], c["property"],
                   c["value_json"], c["unit"], c["status"], c["conditions"], c["source"]))
    for a in d["artifacts"]:
        db.execute("INSERT OR IGNORE INTO artifacts VALUES(?,?,?)", (a["sha256"], a["bytes"], "objects/" + a["sha256"]))
        db.execute("INSERT INTO record_artifacts VALUES(?,?,?,?)", (d["id"], a["sha256"], a["role"], a["original_path"]))


def import_missing(db: sqlite3.Connection, root) -> int:
    """Add record files that are not yet in this database (after a git pull). Runs inside the caller's transaction."""
    have = {r[0] for r in db.execute("SELECT id FROM records")}
    files = [p for p in sorted(Path(root).glob("*/*.json")) if p.stem not in have]
    docs = _ordered([read(p) for p in files], known=have)
    for d in docs:
        insert(db, d)
    return len(docs)


def rebuild(out, root, docs: list[dict] | None = None) -> int:
    """A fresh catalogue with exactly the rows of the record files (same ids, times, payloads). docs: records already
    read (e.g. from_git), else the files under root. A record that exists only in the old catalogue is first written
    as a file, so a rebuild never drops evidence."""
    out = Path(out)
    if docs is None and out.exists():
        old = sqlite3.connect(out.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            names = {p.stem for p in Path(root).glob("*/*.json")}
            for (rid,) in old.execute("SELECT id FROM records"):
                if rid not in names:
                    write(from_db(old, rid), root)
        except sqlite3.DatabaseError:
            pass                                      # not a catalogue (or damaged): nothing to keep from it
        finally:
            old.close()
    tmp = out.with_suffix(".rebuilding")
    tmp.unlink(missing_ok=True)
    arc = Archive(tmp, objects=None)                  # the schema and the append-only triggers
    docs = _ordered(load_all(root) if docs is None else docs)
    with arc.db:
        for d in docs:
            insert(arc.db, d)
    arc.close()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    tmp.replace(out)
    return len(docs)


def check(root) -> list[str]:
    """Every file readable and stored under its own id; its content recomputes to its fingerprint; its id follows from
    the fingerprint and the record it supersedes; every superseded record present; no loop. Empty list = consistent."""
    problems, docs = [], []
    for p in sorted(Path(root).glob("*/*.json")):
        try:
            d = read(p)
        except ValueError as e:
            problems.append(str(e))
            continue
        docs.append(d)
        if p != path_of(d["id"], root):
            problems.append(f"{p.name}: stored under the wrong name")
        shape = [f"{d['id'][:12]}: {f} must hold json or text" for f in ("payload", "provenance")
                 if not (isinstance(d.get(f), dict) and (("json" in d[f]) ^ ("text" in d[f])))]
        problems += shape or verify_doc(d)
    ids = {d["id"] for d in docs}
    problems += [f"{d['id'][:12]}: supersedes {d['supersedes'][:12]}, which has no record file"
                 for d in docs if d["supersedes"] and d["supersedes"] not in ids]
    try:
        _ordered(docs)
    except ValueError as e:
        problems.append(str(e))
    return problems
