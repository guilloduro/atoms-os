"""Impact of a change: everything a change reaches, each with the reason and the path that led there.

A deterministic breadth-first walk over the stored links (no model calls, no heuristics). Which way a change
travels along a link is declared in the ontology, per link type:

* ``"impact": "to_source"``: a change to the link's target reaches its source
  (``Test --verifies--> Requirement``: changing the requirement reaches the test).
* ``"impact": "to_target"``: a change to the source reaches the target
  (``Part --part_of--> Assembly`` with ``"impact_fields": ["mass"]``: a mass change reaches the assembly total).
* ``"impact": "both"``.

``impact_fields`` restricts a link to changes of those fields; what such a link reaches carries the same field
changes onward (a mass change keeps rolling up). An item that is added or removed, or gains or loses a link of
that same type (a part moved into an assembly), also passes it. Anything reached through an unrestricted link
carries an "upstream" cause, which does not pass field-restricted links. Both ends of a removed link are changed
items (``causes_from_diff``), and a removed item reaches everything that was joined to it. Each item is listed
once, by the shortest path; the changed items themselves are not listed.
"""
from __future__ import annotations

from collections import deque
from typing import Any, Dict, Iterable, List, Optional, Set

from .branches import diff, materialize
from .store import ItemStore

UPSTREAM = "upstream"
STRUCTURAL = {"added", "removed"}


def walk(store: ItemStore, causes: Dict[str, Iterable[str]]) -> List[Dict[str, Any]]:
    """Affected items, sorted by path length then id.

    ``causes`` maps each changed item id to what changed on it: field keys, or ``name`` / ``added`` / ``removed``
    / ``link`` / ``link:<rel>``. A link that no longer exists in ``store`` is passed as a ``link:<rel>`` cause on
    both of its ends.
    """
    causes = {k: set(v) for k, v in causes.items()}
    rules = store.ontology.links
    items = {it.id: it for it in store.list_items()}
    links = store.list_links()
    out: Dict[str, Dict[str, Any]] = {}
    queue: deque = deque()

    def reach(item_id: str, why: str, path: List[str], cause: Set[str]) -> None:
        if item_id in causes or item_id in out or item_id not in items:
            return
        it = items[item_id]
        out[item_id] = {"id": item_id, "name": it.name, "type": it.type_id, "why": why, "path": path}
        queue.append((item_id, cause, path))

    for item_id in sorted(causes):
        queue.append((item_id, causes[item_id], [item_id]))

    while queue:
        x, cause, path = queue.popleft()
        for ln in links:
            rule = rules.get(ln.rel_type, {})
            direction = rule.get("impact")
            if direction is None or x not in (ln.source_id, ln.target_id):
                continue
            fields = rule.get("impact_fields")
            if fields:
                hit = cause & set(fields)
                if not hit and not (cause & STRUCTURAL) and f"link:{ln.rel_type}" not in cause:
                    continue
                passed = hit or set(fields)
            else:
                passed = {UPSTREAM}
            triple = f"{ln.source_id} {ln.rel_type} {ln.target_id}"
            what = f" ({', '.join(sorted(hit))} changed)" if fields and hit else ""
            if ln.target_id == x and direction in ("to_source", "both"):
                reach(ln.source_id, triple + what, path + [ln.source_id], passed)
            if ln.source_id == x and direction in ("to_target", "both"):
                reach(ln.target_id, triple + what, path + [ln.target_id], passed)
    return sorted(out.values(), key=lambda a: (len(a["path"]), a["type"], a["id"]))


def impact_of(store: ItemStore, item_id: str, fields: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    """What a change to one item would reach. ``fields`` names what changes (default: the item as a whole)."""
    if store.get_item(item_id) is None:
        raise KeyError(item_id)
    return walk(store, {item_id: set(fields) if fields else {UPSTREAM}})


def causes_from_diff(d: Dict[str, Any]) -> Dict[str, Set[str]]:
    """What changed on each item, from a branch diff (``branches.diff``)."""
    out: Dict[str, Set[str]] = {}
    for c in d["changed"]:
        b, a = c["before"], c["after"]
        keys = {k for k in set(b["values"]) | set(a["values"]) if b["values"].get(k) != a["values"].get(k)}
        if b["name"] != a["name"]:
            keys.add("name")
        out.setdefault(c["id"], set()).update(keys)
    for x in d["added"]:
        out.setdefault(x["id"], set()).add("added")
    for x in d["removed"]:
        out.setdefault(x["id"], set()).add("removed")
    for s, rel, t in d["links_added"] + d["links_removed"]:
        out.setdefault(s, set()).update({"link", f"link:{rel}"})
        out.setdefault(t, set()).update({"link", f"link:{rel}"})
    return out


def impact_of_branch(store: ItemStore, branch_id: str) -> Dict[str, Any]:
    """Everything a branch affects, walked on the record as the branch would leave it.

    Items the branch removes no longer exist on the branch copy, so their former neighbours are found on the
    baseline.
    """
    d = diff(store, branch_id)
    causes = causes_from_diff(d)
    mem = materialize(store, branch_id)
    try:
        affected = walk(mem, causes)
    finally:
        mem.close()
    gone = {x["id"] for x in d["removed"]}
    if gone:
        seen = {a["id"] for a in affected}
        for a in walk(store, {i: {"removed"} for i in gone}):
            if a["id"] not in seen and a["id"] not in causes:
                affected.append(a)
    return {"branch": branch_id, "changed": sorted(causes), "causes": {k: sorted(v) for k, v in causes.items()},
            "affected": affected}
