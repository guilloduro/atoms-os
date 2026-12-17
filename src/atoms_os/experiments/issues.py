"""Engine issues: physics defects found in the engine, and every result they touch.

Building the engine and testing it with experiments are two different activities. An experiment can show that the
engine itself is physically wrong. When it does, the defect is filed in ``issues.json`` with the exact bad versions
of the affected files, as sha256 of their content (the same fingerprints ``record()`` stamps on every result).
Every record computed on one of those versions is then labelled "suspect" until it is re-run on a fixed version.

Register shape::

    {"issues": [{
        "id": "EI-001", "title": "...", "status": "open | fixed | wont_fix",
        "what": "what is wrong", "physics": "the physics it breaks", "effect": "what results it changes and how",
        "files": ["engine/model.py"],
        "found_by": {"experiment": "<slug>", "how": "..."},
        "fixed_in": "<commit>", "fixed_at": "<UTC time>", "fix": "...",
        "bad_sha256": {"engine/model.py": ["<sha256 LF>", "<sha256 CRLF>"]},
        "scope": {"origin_prefixes": [...], "kinds": [...], "variant": "...", "before": "<UTC time>"}   # optional
    }]}

``affected(record)`` decides which issues a record was computed with:

1. a fingerprint the record carries (file_sha256 of the files it used, or the sha256 of a file attached to it, or a
   file listed in an attached manifest) is a bad version -> affected;
2. a record stamped by the recorder (file_sha256 present) with no bad fingerprint -> not affected;
3. a record without file fingerprints (imported by hand) -> the issue's optional scope rules decide.

The experiment that found the issue is never marked: it holds the bad version on purpose, for comparison.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

STATUS = ("open", "fixed", "wont_fix")
REQUIRED = ("id", "title", "status", "what", "physics", "effect", "files", "found_by", "bad_sha256")
HEX = re.compile(r"^[0-9a-f]{64}$")
ID = r"^EI-\d{3}$"


def load(path) -> list[dict]:
    """The issues of a register file; an absent file is an empty register."""
    p = Path(path)
    if not p.is_file():
        return []
    return json.loads(p.read_text(encoding="utf-8"))["issues"]


def save(issues: list[dict], path, id_pattern=ID) -> Path:
    """Validate, then write the register (UTF-8, LF, stable key order so diffs stay small)."""
    validate(issues, id_pattern)
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"issues": issues}, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return p


def content_hashes(path) -> list[str]:
    """sha256 of a file as it is, plus its LF and CRLF forms: a version checked out on Windows and on Linux has
    different bytes, and both must be listed as bad."""
    data = Path(path).read_bytes()
    lf = data.replace(b"\r\n", b"\n")
    forms = [data, lf, lf.replace(b"\n", b"\r\n")]
    return sorted({hashlib.sha256(b).hexdigest() for b in forms})


def validate(issues, id_pattern=ID) -> bool:
    """Every issue complete; ids unique and well formed; a fixed issue names its commit and time; fingerprints are
    sha256 hex strings."""
    seen = set()
    for i in issues:
        missing = [k for k in REQUIRED if not i.get(k)]
        if missing:
            raise ValueError(f"{i.get('id', '?')}: missing {', '.join(missing)}")
        if i["id"] in seen or not re.match(id_pattern, i["id"]):
            raise ValueError(f"issue ids must match {id_pattern} and be unique: {i['id']}")
        seen.add(i["id"])
        if i["status"] not in STATUS:
            raise ValueError(f"{i['id']}: status must be one of {STATUS}")
        if i["status"] == "fixed" and not (i.get("fixed_in") and i.get("fixed_at")):
            raise ValueError(f"{i['id']}: a fixed issue names fixed_in (commit) and fixed_at (time)")
        if not i["found_by"].get("experiment"):
            raise ValueError(f"{i['id']}: found_by names the experiment that found it")
        for p, hs in i["bad_sha256"].items():
            if not hs or not all(HEX.match(h) for h in hs):
                raise ValueError(f"{i['id']}: bad_sha256[{p}] must be sha256 hex strings")
    return True


def _when(s):
    t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _in_scope(rec, sc) -> bool:
    if not sc or not sc.get("kinds"):
        return False
    variants = [v for v in str(rec.get("variant") or "").split(",") if v]
    return (rec.get("kind") in sc["kinds"]
            and (not sc.get("variant") or sc["variant"] in variants)
            and (not sc.get("origin_prefixes") or any(str(rec.get("origin", "")).startswith(p)
                                                      for p in sc["origin_prefixes"]))
            and (not sc.get("before") or bool(rec.get("imported_at")
                                              and _when(rec["imported_at"]) < _when(sc["before"]))))


def affected(rec: dict, issues: list[dict]) -> list[str]:
    """Ids of the issues a record was computed with. rec: kind, variant, origin, imported_at, provenance (dict or JSON
    text) and optionally artifacts (sha256 of the files attached to it)."""
    prov = rec.get("provenance") or {}
    if isinstance(prov, str):
        prov = json.loads(prov or "{}")
    files = prov.get("file_sha256") or {}
    hashes = set(files.values()) | set(rec.get("artifacts") or ())
    out = []
    for i in issues:
        if rec.get("origin") == "experiment/" + i["found_by"]["experiment"]:
            continue                      # the experiment that found it holds the bad version on purpose
        hit = bool(hashes & {h for hs in i["bad_sha256"].values() for h in hs})
        if not hit and not files:
            hit = _in_scope(rec, i.get("scope"))
        if hit:
            out.append(i["id"])
    return out


def label(ids, issues) -> str:
    """One line for reports and screens: 'suspect: computed with EI-001 (title; fixed abc1234, re-run ...)'."""
    if not ids:
        return ""
    by = {i["id"]: i for i in issues}
    parts = []
    for k in ids:
        i = by.get(k, {})
        fix = (f"fixed in {i['fixed_in'][:7]}, re-run on the fixed engine" if i.get("status") == "fixed"
               else "not fixed yet")
        parts.append(f"{k} ({i.get('title', '')}; {fix})")
    return "suspect: computed with " + "; ".join(parts)


def scan(archive_file, issues) -> list[tuple[str, str, list[str]]]:
    """[(record id, origin, issue ids)] for every latest record the issues touch. Opens the database read-only.
    Fingerprints: the record's provenance, its attached files, and the files listed in an attached manifest
    (a JSON list of {path, sha256}). An unreadable manifest stops the scan: it would hide suspect results."""
    path = Path(archive_file)
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in db.execute("SELECT id, kind, variant, origin, imported_at, provenance "
                                            "FROM latest_records ORDER BY imported_at")]
        arts: dict[str, list[str]] = {}
        for rid, sha, role, obj in db.execute("SELECT ra.record_id, ra.sha256, ra.role, a.object_path "
                                              "FROM record_artifacts ra JOIN artifacts a ON a.sha256 = ra.sha256"):
            arts.setdefault(rid, []).append(sha)
            if role == "manifest":
                try:
                    listed = json.loads((path.parent / obj).read_text(encoding="utf-8"))
                except (OSError, ValueError) as e:
                    raise RuntimeError(f"manifest {sha[:12]} of record {rid[:12]} cannot be read ({e}); "
                                       "suspect marks would be incomplete") from None
                arts[rid] += [f["sha256"] for f in listed if isinstance(f, dict) and f.get("sha256")]
    finally:
        db.close()
    return [(r["id"], r["origin"], ids) for r in rows
            if (ids := affected({**r, "artifacts": arts.get(r["id"], [])}, issues))]
