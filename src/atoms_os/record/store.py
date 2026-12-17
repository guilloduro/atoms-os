"""The item store: typed items and links in SQLite, checked against an ontology, with a hash-chained change log.

Every write states who made it (``actor``), whether that is a ``human`` or an ``agent``, and why (``reason``).
The write and its change record are committed in one transaction, so data and history cannot drift apart.

Agents do not write the baseline directly. Item, link, bundle and ontology writes with ``actor_type="agent"`` are
refused; an agent opens a branch and proposes there (``branches.py``), and only a person merges. A merge replays
the agent's operations under the person's approval, so each change is still logged with the agent as its author.
``actor_type`` is declared by the caller, not authenticated: this guard stops honest mistakes and keeps agent
tooling on the branch path, it is not a security boundary.

The change log is append-only in two ways: SQLite triggers refuse UPDATE and DELETE on it, and each record's
hash is the SHA-256 of the canonical JSON list of its fields and the previous record's hash, so ``verify_log()``
finds a record altered by other means. This is tamper-evident, not tamper-proof: someone with write access to the
file can drop the triggers and rebuild the whole chain, or delete records from the end, which leaves a valid
shorter chain.

Items and their values use an entity-attribute-value layout (``items`` + ``item_values``) so object types can
change through the ontology without schema migrations. The ontology itself is stored in the database (``meta``)
and its replacement is logged like any other change.

Storage: the ``db_path`` argument; ``":memory:"`` keeps everything in memory (tests, branch copies).
"""
from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from .model import ChangeRecord, Item, Link, canonical_json, utc_now_iso
from .ontology import Ontology, RecordRefused, is_empty, validate

GENESIS = "genesis"

#: Change-log actions that change the baseline's data or ontology. Agents may not perform them directly.
BASELINE_WRITES = ("set_ontology", "create_item", "update_item", "delete_item", "add_link", "remove_link")
AGENT_REFUSED = ("agents cannot change the baseline directly: open a branch, propose the change there, and a "
                 "person merges it (atoms_os.record.branches)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    type_id TEXT NOT NULL,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS item_values (
    item_id TEXT NOT NULL,
    field_key TEXT NOT NULL,
    value_json TEXT,
    PRIMARY KEY (item_id, field_key),
    FOREIGN KEY (item_id) REFERENCES items(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS links (
    source_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    rel_type TEXT NOT NULL,
    metadata_json TEXT,
    PRIMARY KEY (source_id, target_id, rel_type)
);

CREATE TABLE IF NOT EXISTS change_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    actor TEXT NOT NULL,
    actor_type TEXT NOT NULL CHECK (actor_type IN ('human', 'agent')),
    action TEXT NOT NULL,
    target_id TEXT NOT NULL,
    changes_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS change_log_no_update BEFORE UPDATE ON change_log
BEGIN
    SELECT RAISE(ABORT, 'change_log is append-only and cannot be updated');
END;

CREATE TRIGGER IF NOT EXISTS change_log_no_delete BEFORE DELETE ON change_log
BEGIN
    SELECT RAISE(ABORT, 'change_log is append-only and cannot be deleted');
END;

CREATE INDEX IF NOT EXISTS idx_items_type ON items(type_id);
CREATE INDEX IF NOT EXISTS idx_links_source ON links(source_id);
CREATE INDEX IF NOT EXISTS idx_links_target ON links(target_id);
CREATE INDEX IF NOT EXISTS idx_links_rel ON links(rel_type);
CREATE INDEX IF NOT EXISTS idx_log_target ON change_log(target_id);
"""


class ItemStore:
    """Typed items and links with an audited, hash-chained change log."""

    def __init__(self, db_path: Union[str, Path] = ":memory:"):
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(self.db_path)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys = ON")
        if self.db_path != ":memory:":
            self.con.execute("PRAGMA journal_mode = WAL")
        self.con.executescript(SCHEMA)
        self._verified = None
        self._agent_writes = 0  # > 0 only on a branch copy or while a person's merge replays a branch
        self._ontology: Optional[Ontology] = None
        self._load_ontology()

    def close(self) -> None:
        self.con.close()

    def __enter__(self) -> "ItemStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @contextlib.contextmanager
    def _tx(self):
        """Nest writes with savepoints; only the outer transaction commits."""
        nested = self.con.in_transaction
        self.con.execute("SAVEPOINT item_write" if nested else "BEGIN IMMEDIATE")
        try:
            yield
            self.con.execute("RELEASE item_write") if nested else self.con.commit()
        except BaseException:
            if nested:
                self.con.execute("ROLLBACK TO item_write")
                self.con.execute("RELEASE item_write")
            else:
                self.con.rollback()
            raise

    @contextlib.contextmanager
    def _agent_writes_approved(self):
        """Let agent-authored operations through: used by ``branches`` for branch copies and a person's merge."""
        self._agent_writes += 1
        try:
            yield
        finally:
            self._agent_writes -= 1

    def _refuse_agent(self, actor_type: str) -> None:
        if actor_type == "agent" and not self._agent_writes:
            raise RecordRefused(AGENT_REFUSED)

    @contextlib.contextmanager
    def batch(self):
        """Atomic group of normal, audited writes: all of them land, or none."""
        with self._tx():
            yield self

    # ------------------------------------------------------------------ ontology

    def _load_ontology(self) -> None:
        row = self.con.execute("SELECT value FROM meta WHERE key = 'ontology'").fetchone()
        self._ontology = Ontology.from_dict(json.loads(row[0])) if row else None

    @property
    def ontology(self) -> Ontology:
        if self._ontology is None:
            raise RecordRefused("this store has no ontology yet; call set_ontology() first")
        return self._ontology

    def set_ontology(self, ontology: Union[Ontology, Dict[str, Any]], actor: str, actor_type: str,
                     reason: str) -> Ontology:
        """Install or replace the ontology. Refused if any item or link already stored would not fit it."""
        self._refuse_agent(actor_type)
        onto = ontology if isinstance(ontology, Ontology) else Ontology.from_dict(ontology)
        errors = validate(onto, self._bundle_items(), self._bundle_links())
        if errors:
            raise RecordRefused(["the stored data does not fit the new ontology"] + errors)
        with self._tx():
            old = self._ontology.sha256() if self._ontology else None
            self.con.execute("INSERT INTO meta (key, value) VALUES ('ontology', ?) "
                             "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (json.dumps(onto.to_dict()),))
            self._append_log(actor, actor_type, "set_ontology", onto.spec.get("name", "ontology"),
                             {"sha256": onto.sha256(), "previous_sha256": old, "version": onto.spec.get("version")},
                             reason)
        self._ontology = onto
        return onto

    def check_all(self) -> List[str]:
        """Every place the stored data does not fit the ontology (empty list: clean)."""
        return validate(self.ontology, self._bundle_items(), self._bundle_links())

    def _bundle_items(self) -> List[Dict[str, Any]]:
        return [{"id": it.id, "type": it.type_id, "name": it.name, "values": it.values} for it in self.list_items()]

    def _bundle_links(self) -> List[Dict[str, Any]]:
        return [{"source": ln.source_id, "target": ln.target_id, "rel": ln.rel_type, "props": ln.metadata or {}}
                for ln in self.list_links()]

    # ------------------------------------------------------------------ audit log

    def _append_log(self, actor: str, actor_type: str, action: str, target_id: str, changes: Dict[str, Any],
                    reason: str, timestamp: Optional[str] = None) -> ChangeRecord:
        if not actor or not actor.strip():
            raise RecordRefused("actor must be specified")
        if actor_type not in ("human", "agent"):
            raise RecordRefused(f"actor_type must be 'human' or 'agent', got '{actor_type}'")
        if not reason or not reason.strip():
            raise RecordRefused("a reason must be given for every change")
        ts = timestamp or utc_now_iso()
        row = self.con.execute("SELECT hash FROM change_log ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = row["hash"] if row else GENESIS
        new_hash = ChangeRecord.compute_hash(prev_hash, ts, actor.strip(), actor_type, action, target_id, changes,
                                             reason.strip())
        cur = self.con.execute(
            "INSERT INTO change_log (timestamp, actor, actor_type, action, target_id, changes_json, reason, "
            "prev_hash, hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, actor.strip(), actor_type, action, target_id, canonical_json(changes),
             reason.strip(), prev_hash, new_hash))
        return ChangeRecord(cur.lastrowid, ts, actor.strip(), actor_type, action, target_id, changes, reason.strip(),
                            prev_hash, new_hash)

    def log(self, actor: str, actor_type: str, action: str, target_id: str, changes: Dict[str, Any],
            reason: str) -> ChangeRecord:
        """Append a record that is not an item, link or ontology write (used by branches: open, merge, discard)."""
        if action in BASELINE_WRITES:
            raise RecordRefused(f"log() does not record '{action}'; that change goes through its store method"
                                + (f"; {AGENT_REFUSED}" if actor_type == "agent" else ""))
        with self._tx():
            return self._append_log(actor, actor_type, action, target_id, changes, reason)

    def verify_log(self, incremental: bool = False) -> Tuple[bool, int, str]:
        """Check the hash chain. Returns ``(is_valid, count_or_broken_seq, message)``.

        With ``incremental=True`` a prefix already verified on this connection is trusted while SQLite reports no
        outside write (``PRAGMA data_version``) and no schema change; a full check is the default.
        """
        version = (self.con.execute("PRAGMA data_version").fetchone()[0],
                   self.con.execute("PRAGMA schema_version").fetchone()[0])
        checkpoint = self._verified if incremental and not self.con.in_transaction else None
        seq0, count0, prev_hash = 0, 0, GENESIS
        if checkpoint and checkpoint[0] == version:
            _, seq0, count0, prev_hash = checkpoint
            tail = self.con.execute("SELECT hash FROM change_log WHERE seq = ?", (seq0,)).fetchone()
            if seq0 and (not tail or tail[0] != prev_hash):
                seq0, count0, prev_hash = 0, 0, GENESIS
        rows = self.con.execute("SELECT * FROM change_log WHERE seq > ? ORDER BY seq", (seq0,)).fetchall()
        if not rows and not count0:
            return True, 0, "Change log is empty."
        for r in rows:
            expected = ChangeRecord.compute_hash(prev_hash, r["timestamp"], r["actor"], r["actor_type"], r["action"],
                                                 r["target_id"], json.loads(r["changes_json"]), r["reason"])
            if r["prev_hash"] != prev_hash:
                return False, r["seq"], f"Hash chain broken at seq {r['seq']}: prev_hash mismatch."
            if r["hash"] != expected:
                return False, r["seq"], f"Hash chain broken at seq {r['seq']}: hash mismatch (record altered)."
            prev_hash = r["hash"]
        count = count0 + len(rows)
        if not self.con.in_transaction:
            self._verified = (version, rows[-1]["seq"] if rows else seq0, count, prev_hash)
        return True, count, f"Change log verified: {count} records intact."

    def get_history(self, target_id: Optional[str] = None) -> List[ChangeRecord]:
        """Change records in order, optionally only those about one item (or branch, or ontology)."""
        if target_id:
            rows = self.con.execute("SELECT * FROM change_log WHERE target_id = ? ORDER BY seq", (target_id,))
        else:
            rows = self.con.execute("SELECT * FROM change_log ORDER BY seq")
        return [ChangeRecord(r["seq"], r["timestamp"], r["actor"], r["actor_type"], r["action"], r["target_id"],
                             json.loads(r["changes_json"]), r["reason"], r["prev_hash"], r["hash"]) for r in rows]

    def head_seq(self) -> int:
        return self.con.execute("SELECT COALESCE(MAX(seq), 0) FROM change_log").fetchone()[0]

    # ------------------------------------------------------------------ items

    def new_id(self, type_id: str) -> str:
        """Next id for a type, e.g. ``REQ-07``. Never reuses an id, even of a deleted item: its history stays its own."""
        prefix = self.ontology.prefix(type_id)
        existing = {r[0] for r in self.con.execute("SELECT id FROM items")}
        existing |= {r[0] for r in self.con.execute("SELECT DISTINCT target_id FROM change_log")}
        nums = [int(m.group(1)) for i in existing if (m := re.fullmatch(rf"{re.escape(prefix)}-(\d+)", i))]
        return f"{prefix}-{(max(nums) + 1 if nums else 1):02d}"

    def create_item(self, item: Item, actor: str, actor_type: str, reason: str) -> Item:
        """Create an item. Refused unless it fits its object type; an empty id gets the next one for its type."""
        self._refuse_agent(actor_type)
        with self._tx():
            if is_empty(item.name):
                raise RecordRefused(f"{item.type_id} {item.id or '(new)'}: missing name")
            values = {k: v for k, v in item.values.items() if not is_empty(v)}
            item_id = item.id or self.new_id(item.type_id)
            errors = self.ontology.check_item(item.type_id, values, f"{item.type_id} {item_id}")
            if errors:
                raise RecordRefused(errors)
            if self.con.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone():
                raise RecordRefused(f"item '{item_id}' already exists")
            ts = utc_now_iso()
            self.con.execute("INSERT INTO items (id, type_id, name, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                             (item_id, item.type_id, item.name.strip(), ts, ts))
            for k, val in values.items():
                self.con.execute("INSERT INTO item_values (item_id, field_key, value_json) VALUES (?, ?, ?)",
                                 (item_id, k, json.dumps(val, ensure_ascii=False)))
            new = Item(item_id, item.type_id, item.name.strip(), values, ts, ts)
            self._append_log(actor, actor_type, "create_item", item_id, new.to_dict(), reason, ts)
        return self.get_item(item_id)

    def get_item(self, item_id: str) -> Optional[Item]:
        r = self.con.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if not r:
            return None
        values = {row["field_key"]: json.loads(row["value_json"]) for row in
                  self.con.execute("SELECT field_key, value_json FROM item_values WHERE item_id = ?", (item_id,))}
        return Item(r["id"], r["type_id"], r["name"], values, r["created_at"], r["updated_at"])

    def update_item(self, item_id: str, values: Dict[str, Any], actor: str, actor_type: str, reason: str,
                    name: Optional[str] = None) -> Item:
        """Change some values (``None`` or ``""`` clears a field) and/or the name. The whole item is re-checked."""
        self._refuse_agent(actor_type)
        with self._tx():
            item = self.get_item(item_id)
            if not item:
                raise RecordRefused(f"item '{item_id}' not found")
            merged = dict(item.values)
            for k, v in values.items():
                if is_empty(v):
                    merged.pop(k, None)
                else:
                    merged[k] = v
            new_name = item.name if name is None else name.strip()
            if not new_name:
                raise RecordRefused(f"{item.type_id} {item_id}: missing name")
            errors = self.ontology.check_item(item.type_id, merged, f"{item.type_id} {item_id}")
            if errors:
                raise RecordRefused(errors)
            delta = {k: {"old": item.values.get(k), "new": merged.get(k)}
                     for k in sorted(set(item.values) | set(merged)) if item.values.get(k) != merged.get(k)}
            if new_name != item.name:
                delta["_name"] = {"old": item.name, "new": new_name}
            ts = utc_now_iso()
            self.con.execute("UPDATE items SET name = ?, updated_at = ? WHERE id = ?", (new_name, ts, item_id))
            self.con.execute("DELETE FROM item_values WHERE item_id = ?", (item_id,))
            for k, val in merged.items():
                self.con.execute("INSERT INTO item_values (item_id, field_key, value_json) VALUES (?, ?, ?)",
                                 (item_id, k, json.dumps(val, ensure_ascii=False)))
            self._append_log(actor, actor_type, "update_item", item_id, {"delta": delta}, reason, ts)
        return self.get_item(item_id)

    def delete_item(self, item_id: str, actor: str, actor_type: str, reason: str) -> None:
        """Delete an item. Each of its links is removed and logged first, so history keeps what it was joined to."""
        self._refuse_agent(actor_type)
        with self._tx():
            item = self.get_item(item_id)
            if not item:
                raise RecordRefused(f"item '{item_id}' not found")
            for ln in self.list_links(source_id=item_id) + self.list_links(target_id=item_id):
                self.remove_link(ln.source_id, ln.target_id, ln.rel_type, actor, actor_type, reason)
            self.con.execute("DELETE FROM item_values WHERE item_id = ?", (item_id,))
            self.con.execute("DELETE FROM items WHERE id = ?", (item_id,))
            self._append_log(actor, actor_type, "delete_item", item_id, item.to_dict(), reason)

    def _items_from_rows(self, rows) -> List[Item]:
        items = {r["id"]: Item(r["id"], r["type_id"], r["name"], {}, r["created_at"], r["updated_at"]) for r in rows}
        ids = list(items)
        for offset in range(0, len(ids), 800):  # stay under SQLite's bound-parameter limit
            chunk = ids[offset:offset + 800]
            marks = ",".join("?" for _ in chunk)
            for r in self.con.execute(f"SELECT * FROM item_values WHERE item_id IN ({marks})", chunk):
                items[r["item_id"]].values[r["field_key"]] = json.loads(r["value_json"])
        return list(items.values())

    def get_items(self, item_ids: Iterable[str]) -> List[Item]:
        """Bulk read without one values query per item."""
        ids = sorted(set(item_ids))
        rows = []
        for offset in range(0, len(ids), 800):
            chunk = ids[offset:offset + 800]
            marks = ",".join("?" for _ in chunk)
            rows.extend(self.con.execute(f"SELECT * FROM items WHERE id IN ({marks}) ORDER BY id", chunk))
        return self._items_from_rows(rows)

    def list_items(self, type_id: Optional[str] = None) -> List[Item]:
        where, args = ("WHERE type_id = ?", (type_id,)) if type_id else ("", ())
        return self._items_from_rows(self.con.execute(f"SELECT * FROM items {where} ORDER BY id", args).fetchall())

    # ------------------------------------------------------------------ links

    def _reaches(self, start: str, goal: str, rel: str) -> bool:
        row = self.con.execute(
            """WITH RECURSIVE down(id) AS (
                   SELECT ? UNION SELECT l.target_id FROM links l JOIN down d ON l.source_id = d.id
                   WHERE l.rel_type = ?)
               SELECT 1 FROM down WHERE id = ? LIMIT 1""", (start, rel, goal)).fetchone()
        return row is not None

    def add_link(self, source_id: str, target_id: str, rel_type: str, actor: str, actor_type: str, reason: str,
                 metadata: Optional[Dict[str, Any]] = None) -> Link:
        """Link two existing items. Refused if the ontology does not allow it, it exists, or it closes a cycle."""
        self._refuse_agent(actor_type)
        with self._tx():
            s, t = self.get_item(source_id), self.get_item(target_id)
            if s is None:
                raise RecordRefused(f"source item '{source_id}' does not exist")
            if t is None:
                raise RecordRefused(f"target item '{target_id}' does not exist")
            if source_id == target_id:
                raise RecordRefused("an item cannot link to itself")
            label = f"{rel_type} {source_id}->{target_id}"
            errors = self.ontology.check_link(rel_type, s.type_id, t.type_id, metadata, label)
            if errors:
                raise RecordRefused(errors)
            if self.list_links(source_id, target_id, rel_type):
                raise RecordRefused(f"{label} already exists")
            if self.ontology.links[rel_type].get("acyclic") and self._reaches(target_id, source_id, rel_type):
                raise RecordRefused(f"{label} would close a cycle of {rel_type} links")
            meta = {k: v for k, v in (metadata or {}).items() if not is_empty(v)}
            self.con.execute("INSERT INTO links (source_id, target_id, rel_type, metadata_json) VALUES (?, ?, ?, ?)",
                             (source_id, target_id, rel_type, json.dumps(meta, ensure_ascii=False)))
            link = Link(source_id, target_id, rel_type, meta)
            self._append_log(actor, actor_type, "add_link", source_id, link.to_dict(), reason)
        return link

    def remove_link(self, source_id: str, target_id: str, rel_type: str, actor: str, actor_type: str,
                    reason: str) -> None:
        self._refuse_agent(actor_type)
        with self._tx():
            old = self.list_links(source_id, target_id, rel_type)
            if not old:
                raise RecordRefused(f"there is no {rel_type} link from {source_id} to {target_id}")
            self.con.execute("DELETE FROM links WHERE source_id = ? AND target_id = ? AND rel_type = ?",
                             (source_id, target_id, rel_type))
            self._append_log(actor, actor_type, "remove_link", source_id, old[0].to_dict(), reason)

    def list_links(self, source_id: Optional[str] = None, target_id: Optional[str] = None,
                   rel_type: Optional[str] = None) -> List[Link]:
        clauses, params = [], []
        for col, val in (("source_id", source_id), ("target_id", target_id), ("rel_type", rel_type)):
            if val:
                clauses.append(f"{col} = ?")
                params.append(val)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.con.execute(f"SELECT * FROM links {where} ORDER BY source_id, rel_type, target_id", params)
        return [Link(r["source_id"], r["target_id"], r["rel_type"], json.loads(r["metadata_json"] or "{}"))
                for r in rows]

    # ------------------------------------------------------------------ bulk load / export

    def load_bundle(self, bundle: Dict[str, Any], actor: str, actor_type: str, reason: str) -> Dict[str, int]:
        """Load ``{"items": [...], "links": [...]}`` atomically.

        The whole bundle is checked first and every error is reported at once; nothing is written unless it all
        fits. Links may point at items already in the store.
        """
        self._refuse_agent(actor_type)
        items, links = bundle.get("items", []), bundle.get("links", [])
        existing = {r[0]: r[1] for r in self.con.execute("SELECT id, type_id FROM items")}
        errors = validate(self.ontology, items, links, existing)
        if errors:
            raise RecordRefused(errors)
        with self._tx():
            for it in items:
                self.create_item(Item(it["id"], it["type"], it["name"], dict(it.get("values", {}))),
                                 actor, actor_type, reason)
            for ln in links:
                self.add_link(ln["source"], ln["target"], ln["rel"], actor, actor_type, reason, ln.get("props"))
        return {"items": len(items), "links": len(links)}

    def export_dict(self) -> Dict[str, Any]:
        """Everything, ready for JSON: ontology, items, links and the change log."""
        return {"ontology": self._ontology.to_dict() if self._ontology else None,
                "items": [it.to_dict() for it in self.list_items()],
                "links": [ln.to_dict() for ln in self.list_links()],
                "change_log": [rec.to_dict() for rec in self.get_history()]}
