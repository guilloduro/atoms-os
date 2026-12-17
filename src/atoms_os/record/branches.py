"""Branches: proposed changes that leave the baseline alone until a person merges them.

A branch is an ordered list of edit operations stored next to the data. Reading a branch replays its operations
on an in-memory copy of the baseline, so the baseline never changes. Every proposal is first applied to that
copy, so it is checked by exactly the same ontology and store rules as a direct edit before it is stored.

Merge rules, enforced here:

* Only a human can merge, and must give a reason. Agents can open branches and propose, never merge; the store
  itself refuses agent writes to the baseline (``store.py``), so a branch is the only way an agent's change lands.
* The merge applies exactly what the person reviewed: ``diff()`` returns a ``digest`` (SHA-256 of the branch id,
  its base and every operation with its author), ``merge()`` requires it as ``reviewed`` and refuses if the
  branch changed since (an operation added, or the branch updated from the baseline).
* If the baseline changed an item the branch touches after the branch was opened, the merge is refused as a
  conflict until the branch is updated from the baseline (``update_from_base``).
* The operations are replayed on the baseline in one transaction, each logged with its original author and the
  branch id, and the whole result is re-checked against the ontology before that transaction commits; if it
  is not clean, nothing lands.

Every merge writes a baseline record (snapshot, who, when, why, the reviewed digest, and the inverse of each
change). Any two baselines can be compared. A revert is a new branch carrying the inverse changes, reviewed and
merged like any other, so history is never edited.

Append-only: SQLite triggers refuse UPDATE and DELETE on ``branches``, ``branch_ops``, ``branch_events`` and
``baselines``. A branch's status (open, merged, discarded) and its base are read from its appended events. Each
baseline record is hashed (canonical JSON, chained to the previous baseline) and its hash is written into the
merge's change-log record, so ``verify_baselines()`` together with ``ItemStore.verify_log()`` detects a baseline
edited after the triggers were dropped. Tamper-evident, not tamper-proof, like the change log.

Operations: ``create`` {id?, type, name, values}, ``update`` {id, values, name?}, ``delete`` {id},
``link`` {source, target, rel, props?}, ``unlink`` {source, target, rel}.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from .model import Item, sha256_of, utc_now_iso
from .ontology import RecordRefused
from .store import GENESIS, ItemStore

TABLES = ("branches", "branch_ops", "branch_events", "baselines")

SCHEMA = """
CREATE TABLE IF NOT EXISTS branches (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, author TEXT NOT NULL, author_type TEXT NOT NULL,
    created TEXT NOT NULL, base_seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS branch_ops (
    branch_id TEXT NOT NULL, n INTEGER NOT NULL, op TEXT NOT NULL, args TEXT NOT NULL,
    actor TEXT NOT NULL, actor_type TEXT NOT NULL, PRIMARY KEY (branch_id, n)
);
CREATE TABLE IF NOT EXISTS branch_events (
    branch_id TEXT NOT NULL, n INTEGER NOT NULL,
    event TEXT NOT NULL CHECK (event IN ('rebase', 'merged', 'discarded')),
    base_seq INTEGER, actor TEXT NOT NULL, actor_type TEXT NOT NULL, at TEXT NOT NULL,
    PRIMARY KEY (branch_id, n)
);
CREATE TABLE IF NOT EXISTS baselines (
    id TEXT PRIMARY KEY, branch_id TEXT NOT NULL, name TEXT NOT NULL, merged_by TEXT NOT NULL, reason TEXT NOT NULL,
    created TEXT NOT NULL, seq INTEGER NOT NULL, snapshot TEXT NOT NULL, inverse TEXT NOT NULL,
    reviewed TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL
);
""" + "".join(f"""
CREATE TRIGGER IF NOT EXISTS {t}_no_update BEFORE UPDATE ON {t}
BEGIN
    SELECT RAISE(ABORT, '{t} is append-only and cannot be updated');
END;
CREATE TRIGGER IF NOT EXISTS {t}_no_delete BEFORE DELETE ON {t}
BEGIN
    SELECT RAISE(ABORT, '{t} is append-only and cannot be deleted');
END;
""" for t in TABLES)

BRANCH_ACTIONS = ("open_branch", "merge_branch", "rebase_branch", "discard_branch")


def _ensure(store: ItemStore) -> None:
    # executescript commits any open transaction, so it runs once per connection, outside writes.
    if not getattr(store, "_branch_schema", False):
        store.con.executescript(SCHEMA)
        store._branch_schema = True


def _apply(store: ItemStore, op: str, a: Dict[str, Any], actor: str, actor_type: str, reason: str) -> Dict[str, Any]:
    """One edit operation, through the same store methods a direct edit uses."""
    who = dict(actor=actor, actor_type=actor_type, reason=reason)
    if op == "create":
        it = store.create_item(Item(a.get("id") or "", a.get("type"), a.get("name") or "", dict(a.get("values") or {})),
                               **who)
        return {"id": it.id}
    if op == "update":
        if store.get_item(a.get("id")) is None:
            raise RecordRefused(f"'{a.get('id')}' does not exist")
        store.update_item(a["id"], dict(a.get("values") or {}), name=a.get("name"), **who)
    elif op == "delete":
        store.delete_item(a.get("id"), **who)
    elif op == "link":
        store.add_link(a.get("source"), a.get("target"), a.get("rel"), metadata=a.get("props"), **who)
    elif op == "unlink":
        store.remove_link(a.get("source"), a.get("target"), a.get("rel"), **who)
    else:
        raise RecordRefused(f"unknown operation '{op}'")
    return {"id": a.get("id") or a.get("source")}


def _touched(op: str, a: Dict[str, Any]) -> List[str]:
    keys = ("source", "target") if op in ("link", "unlink") else ("id",)
    return [a[k] for k in keys if a.get(k)]


def _branch(store: ItemStore, branch_id: str) -> Dict[str, Any]:
    """The branch row plus its current ``status`` and ``base_seq``, read from its appended events."""
    _ensure(store)
    row = store.con.execute("SELECT * FROM branches WHERE id = ?", (branch_id,)).fetchone()
    if row is None:
        raise RecordRefused(f"no branch '{branch_id}'")
    b = {**dict(row), "status": "open"}
    for e in store.con.execute("SELECT event, base_seq FROM branch_events WHERE branch_id = ? ORDER BY n",
                               (branch_id,)):
        if e["event"] == "rebase":
            b["base_seq"] = e["base_seq"]
        else:
            b["status"] = e["event"]
    return b


def _event(store: ItemStore, branch_id: str, event: str, actor: str, actor_type: str,
           base_seq: Optional[int] = None) -> None:
    n = store.con.execute("SELECT COALESCE(MAX(n), 0) + 1 FROM branch_events WHERE branch_id = ?",
                          (branch_id,)).fetchone()[0]
    store.con.execute("INSERT INTO branch_events VALUES (?, ?, ?, ?, ?, ?, ?)",
                      (branch_id, n, event, base_seq, actor, actor_type, utc_now_iso()))


def _ops(store: ItemStore, branch_id: str) -> List[Tuple[str, Dict[str, Any], str, str]]:
    rows = store.con.execute("SELECT op, args, actor, actor_type FROM branch_ops WHERE branch_id = ? ORDER BY n",
                             (branch_id,)).fetchall()
    return [(r["op"], json.loads(r["args"]), r["actor"], r["actor_type"]) for r in rows]


def _review_digest(b: Dict[str, Any], ops: List[Tuple[str, Dict[str, Any], str, str]]) -> str:
    """What a reviewer saw: the branch, the baseline point it applies to, and every operation with its author."""
    return sha256_of({"branch": b["id"], "base_seq": b["base_seq"], "ops": [list(o) for o in ops]})


def _next_id(store: ItemStore, table: str, prefix: str) -> str:
    nums = [int(m.group(1)) for (i,) in store.con.execute(f"SELECT id FROM {table}").fetchall()
            if (m := re.fullmatch(rf"{prefix}-(\d+)", i))]
    return f"{prefix}-{(max(nums) + 1 if nums else 1):03d}"


def open_branch(store: ItemStore, name: str, actor: str, actor_type: str) -> str:
    """Open a branch from the baseline as it is now. Humans and agents may open branches."""
    _ensure(store)
    name = (name or "").strip()
    if not name:
        raise RecordRefused("a branch needs a name")
    with store._tx():
        bid = _next_id(store, "branches", "BR")
        seq = store.head_seq()
        store.con.execute("INSERT INTO branches VALUES (?, ?, ?, ?, ?, ?)",
                          (bid, name, actor, actor_type, utc_now_iso(), seq))
        store._append_log(actor, actor_type, "open_branch", bid, {"name": name, "base_seq": seq},
                          f"Opened branch {bid}: {name}")
    return bid


def _materialize(store: ItemStore, branch_id: str, ops: List[Tuple[str, Dict[str, Any], str, str]]) -> ItemStore:
    mem = ItemStore(":memory:")
    if store.con.in_transaction:
        raise RecordRefused("cannot copy the store in the middle of a write")
    store.con.backup(mem.con)
    mem._load_ontology()
    mem._agent_writes += 1  # a scratch copy: agents' proposals are applied here, never to the baseline
    for op, a, actor, actor_type in ops:
        _apply(mem, op, a, actor, actor_type, f"branch {branch_id}")
    return mem


def materialize(store: ItemStore, branch_id: str) -> ItemStore:
    """The baseline with the branch's operations applied, as a separate in-memory store. The caller closes it."""
    _branch(store, branch_id)
    return _materialize(store, branch_id, _ops(store, branch_id))


def propose(store: ItemStore, branch_id: str, op: str, args: Dict[str, Any], actor: str,
            actor_type: str) -> Dict[str, Any]:
    """Check one edit against the branch as it stands, then store it. Returns what it created or changed."""
    b = _branch(store, branch_id)
    if b["status"] != "open":
        raise RecordRefused(f"branch {branch_id} is {b['status']}")
    mem = materialize(store, branch_id)
    try:
        out = _apply(mem, op, dict(args), actor, actor_type, f"branch {branch_id}")
    finally:
        mem.close()
    if op == "create":
        args = {**args, "id": out["id"]}  # the replay must make the same id
    with store._tx():
        n = store.con.execute("SELECT COALESCE(MAX(n), 0) + 1 FROM branch_ops WHERE branch_id = ?",
                              (branch_id,)).fetchone()[0]
        store.con.execute("INSERT INTO branch_ops VALUES (?, ?, ?, ?, ?, ?)",
                          (branch_id, n, op, json.dumps(args), actor, actor_type))
    return out


def conflicts(store: ItemStore, branch_id: str) -> List[str]:
    """Items this branch touches that the baseline changed after the branch was opened (or last updated)."""
    b = _branch(store, branch_id)
    touched = {i for op, a, _, _ in _ops(store, branch_id) for i in _touched(op, a)}
    marks = ",".join("?" for _ in BRANCH_ACTIONS)
    rows = store.con.execute(f"SELECT DISTINCT target_id FROM change_log WHERE seq > ? AND action NOT IN ({marks})",
                             (b["base_seq"], *BRANCH_ACTIONS)).fetchall()
    changed = {r[0] for r in rows}
    # A link record is filed under its source; count its target as touched too.
    for r in store.con.execute("SELECT changes_json FROM change_log WHERE seq > ? AND action IN "
                               "('add_link', 'remove_link')", (b["base_seq"],)):
        changed.add(json.loads(r[0]).get("target_id"))
    return sorted(touched & changed)


def _brief(it: Item) -> Dict[str, Any]:
    return {"name": it.name, "type": it.type_id, "values": it.values}


def diff(store: ItemStore, branch_id: str) -> Dict[str, Any]:
    """Before/after of every item and link the branch changes, its conflicts, and the ``digest`` to merge it with.

    The digest covers the branch, its base and the operations listed here; ``merge(..., reviewed=digest)``
    refuses if any of them changed after this diff was read.
    """
    b = _branch(store, branch_id)
    ops = _ops(store, branch_id)
    mem = _materialize(store, branch_id, ops)
    try:
        before = {it.id: it for it in store.list_items()}
        after = {it.id: it for it in mem.list_items()}
        lb = {(l.source_id, l.rel_type, l.target_id) for l in store.list_links()}
        la = {(l.source_id, l.rel_type, l.target_id) for l in mem.list_links()}
    finally:
        mem.close()
    changed = [{"id": i, "before": _brief(before[i]), "after": _brief(after[i])}
               for i in sorted(before.keys() & after.keys())
               if before[i].name != after[i].name or before[i].values != after[i].values]
    return {"branch": b, "ops": len(ops), "digest": _review_digest(b, ops),
            "op_list": [{"op": op, "args": a, "actor": who, "actor_type": wt} for op, a, who, wt in ops],
            "added": [{"id": i, **_brief(after[i])} for i in sorted(after.keys() - before.keys())],
            "removed": [{"id": i, **_brief(before[i])} for i in sorted(before.keys() - after.keys())],
            "changed": changed,
            "links_added": [list(x) for x in sorted(la - lb)], "links_removed": [list(x) for x in sorted(lb - la)],
            "conflicts": conflicts(store, branch_id)}


def _snapshot(store: ItemStore) -> Dict[str, Any]:
    return {"items": {it.id: _brief(it) for it in store.list_items()},
            "links": sorted([l.source_id, l.rel_type, l.target_id] for l in store.list_links())}


def _inverse_of(store: ItemStore, op: str, a: Dict[str, Any]) -> Optional[List[Tuple[str, Dict[str, Any]]]]:
    """Operations that undo ``op``, worked out on the baseline just before it is applied (None: not invertible)."""
    if op == "create":
        return [("delete", {"id": a["id"]})]
    if op == "link":
        return [("unlink", {k: a[k] for k in ("source", "target", "rel")})]
    if op == "unlink":
        old = store.list_links(a["source"], a["target"], a["rel"])
        return [("link", {**{k: a[k] for k in ("source", "target", "rel")}, "props": old[0].metadata if old else {}})]
    if op == "update":
        it = store.get_item(a["id"])
        inv: Dict[str, Any] = {"id": a["id"], "values": {k: it.values.get(k) for k in (a.get("values") or {})}}
        if a.get("name") is not None:
            inv["name"] = it.name
        return [("update", inv)]
    return None  # delete is not invertible yet: it would need the item and all its links re-created


def _baseline_hash(prev_hash: str, r: Dict[str, Any]) -> str:
    return sha256_of([prev_hash, r["id"], r["branch_id"], r["name"], r["merged_by"], r["reason"], r["created"],
                      r["seq"], r["snapshot"], r["inverse"], r["reviewed"]])


def merge(store: ItemStore, branch_id: str, actor: str, actor_type: str, reason: Optional[str] = None,
          reviewed: Optional[str] = None) -> str:
    """A person merges a branch into the baseline, saying why. Returns the id of the baseline written.

    ``reviewed`` is the ``digest`` from the ``diff()`` the person reviewed; the merge is refused if the branch
    changed since. Everything below runs in one transaction: nothing lands unless all of it does.
    """
    _branch(store, branch_id)
    if actor_type != "human":
        raise RecordRefused("only a person can merge a branch")
    if not (reason or "").strip():
        raise RecordRefused("say why this merge is approved (reason)")
    reason = reason.strip()
    if not (reviewed or "").strip():
        raise RecordRefused("say what was reviewed: pass reviewed=diff(store, branch_id)['digest']")
    with store._tx(), store._agent_writes_approved():
        b = _branch(store, branch_id)
        if b["status"] != "open":
            raise RecordRefused(f"branch {branch_id} is {b['status']}")
        ops = _ops(store, branch_id)
        digest = _review_digest(b, ops)
        if reviewed.strip() != digest:
            raise RecordRefused(f"{branch_id} changed since it was reviewed (it now has {len(ops)} operations, "
                                f"base seq {b['base_seq']}); read diff() again and merge with its digest")
        clash = conflicts(store, branch_id)
        if clash:
            raise RecordRefused(f"conflict: the baseline changed {', '.join(clash)} after {branch_id} was opened; "
                                "update the branch from the baseline first")
        inverse: List[Any] = []
        for op, a, who, who_type in ops:
            inverse.append(_inverse_of(store, op, a))
            _apply(store, op, a, who, who_type, f"Merged from {branch_id} ({b['name']}) by {actor}: {reason}")
        dirty = store.check_all()
        if dirty:
            raise RecordRefused([f"{branch_id} would leave the record unclean"] + dirty)
        _event(store, branch_id, "merged", actor, actor_type)
        flat = None if any(x is None for x in inverse) else [list(x) for inv in reversed(inverse) for x in inv]
        prev = store.con.execute("SELECT hash FROM baselines ORDER BY rowid DESC LIMIT 1").fetchone()
        rec = {"id": _next_id(store, "baselines", "BL"), "branch_id": branch_id, "name": b["name"],
               "merged_by": actor, "reason": reason, "created": utc_now_iso(), "seq": store.head_seq(),
               "snapshot": json.dumps(_snapshot(store)), "inverse": json.dumps(flat), "reviewed": digest}
        prev_hash = prev[0] if prev else GENESIS
        rec["prev_hash"], rec["hash"] = prev_hash, _baseline_hash(prev_hash, rec)
        cols = list(rec)
        store.con.execute(f"INSERT INTO baselines ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                          [rec[c] for c in cols])
        store._append_log(actor, actor_type, "merge_branch", branch_id,
                          {"ops": len(ops), "baseline": rec["id"], "baseline_sha256": rec["hash"], "reviewed": digest},
                          f"Merged {branch_id} ({b['name']}) as {rec['id']}: {reason}")
    return rec["id"]


def verify_baselines(store: ItemStore) -> List[str]:
    """Problems with the baseline records (empty list: intact).

    Recomputes each baseline's hash and its chain, and checks it against the hash written into its merge's
    change-log record. Run ``store.verify_log()`` as well: that is what makes the change-log copy trustworthy.
    """
    _ensure(store)
    logged = {}
    for (changes,) in store.con.execute("SELECT changes_json FROM change_log WHERE action = 'merge_branch'"):
        c = json.loads(changes)
        logged[c.get("baseline")] = c.get("baseline_sha256")
    problems, prev = [], GENESIS
    for r in store.con.execute("SELECT * FROM baselines ORDER BY rowid"):
        r = dict(r)
        if r["prev_hash"] != prev:
            problems.append(f"{r['id']}: chain broken (prev_hash does not match the baseline before it)")
        if r["hash"] != _baseline_hash(r["prev_hash"], r):
            problems.append(f"{r['id']}: hash mismatch (record altered)")
        if logged.get(r["id"]) != r["hash"]:
            problems.append(f"{r['id']}: hash does not match its merge record in the change log")
        prev = r["hash"]
    return problems


def list_baselines(store: ItemStore) -> List[Dict[str, Any]]:
    _ensure(store)
    rows = store.con.execute("SELECT id, branch_id, name, merged_by, reason, created, seq, reviewed, hash, inverse "
                             "FROM baselines ORDER BY rowid").fetchall()
    return [{**{k: r[k] for k in r.keys() if k != "inverse"}, "revertible": json.loads(r["inverse"]) is not None}
            for r in rows]


def compare_baselines(store: ItemStore, a: str, b: str = "now") -> Dict[str, Any]:
    """What moved between two baselines (``"now"`` is the baseline as it is)."""
    _ensure(store)

    def snap(x):
        if x == "now":
            return _snapshot(store)
        row = store.con.execute("SELECT snapshot FROM baselines WHERE id = ?", (x,)).fetchone()
        if row is None:
            raise RecordRefused(f"no baseline '{x}'")
        return json.loads(row[0])

    sa, sb = snap(a), snap(b)
    ia, ib = sa["items"], sb["items"]
    la, lb = {tuple(x) for x in sa["links"]}, {tuple(x) for x in sb["links"]}
    return {"from": a, "to": b,
            "added": [{"id": i, **ib[i]} for i in sorted(ib.keys() - ia.keys())],
            "removed": [{"id": i, **ia[i]} for i in sorted(ia.keys() - ib.keys())],
            "changed": [{"id": i, "before": ia[i], "after": ib[i]} for i in sorted(ia.keys() & ib.keys())
                        if ia[i] != ib[i]],
            "links_added": [list(x) for x in sorted(lb - la)], "links_removed": [list(x) for x in sorted(la - lb)]}


def revert_baseline(store: ItemStore, baseline_id: str, actor: str, actor_type: str) -> str:
    """Open a branch that undoes a baseline's changes. Nothing changes until a person merges it."""
    _ensure(store)
    row = store.con.execute("SELECT name, inverse FROM baselines WHERE id = ?", (baseline_id,)).fetchone()
    if row is None:
        raise RecordRefused(f"no baseline '{baseline_id}'")
    inverse = json.loads(row["inverse"])
    if inverse is None:
        raise RecordRefused(f"{baseline_id} contains an operation that cannot be reverted automatically yet")
    bid = open_branch(store, f"Revert {baseline_id}: {row['name']}", actor, actor_type)
    for op, a in inverse:
        propose(store, bid, op, a, actor, actor_type)
    return bid


def update_from_base(store: ItemStore, branch_id: str, actor: str, actor_type: str) -> None:
    """Re-check the branch on the baseline as it is now; if every change still applies, it no longer conflicts."""
    b = _branch(store, branch_id)
    if b["status"] != "open":
        raise RecordRefused(f"branch {branch_id} is {b['status']}")
    seq = store.head_seq()  # read before the check: a baseline change after it still counts as a conflict
    materialize(store, branch_id).close()  # raises if a change no longer applies
    with store._tx():
        _event(store, branch_id, "rebase", actor, actor_type, seq)
        store._append_log(actor, actor_type, "rebase_branch", branch_id, {"base_seq": seq},
                          f"Updated {branch_id} from the baseline; every change still applies")


def discard(store: ItemStore, branch_id: str, actor: str, actor_type: str) -> None:
    b = _branch(store, branch_id)
    if b["status"] != "open":
        raise RecordRefused(f"branch {branch_id} is {b['status']}")
    with store._tx():
        _event(store, branch_id, "discarded", actor, actor_type)
        store._append_log(actor, actor_type, "discard_branch", branch_id, {}, f"Discarded {branch_id}: {b['name']}")


def list_branches(store: ItemStore) -> List[Dict[str, Any]]:
    """Every branch with its current status, base and number of operations."""
    _ensure(store)
    ids = [r[0] for r in store.con.execute("SELECT id FROM branches ORDER BY rowid")]
    count = dict(store.con.execute("SELECT branch_id, COUNT(*) FROM branch_ops GROUP BY branch_id").fetchall())
    return [{**_branch(store, i), "ops": count.get(i, 0)} for i in ids]
