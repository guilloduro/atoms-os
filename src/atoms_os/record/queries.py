"""Bottleneck queries: questions the record can answer about what stands between today and a milestone.

Each query is a plain function over the store, deterministic for a given ``today``. They read the type and link
names of the starter ontology (``program.py``); a project with other names can copy and adapt them.

* ``questions_to_close_first``: open requirements and decisions that block long-lead parts, ranked by slack.
* ``longest_leads``: the longest-lead parts, their slack, what blocks them, how many real suppliers they have.
* ``requirements_without_test``: requirements to be verified by test with no test linked to them.
* ``supplier_concentration``: suppliers the program leans on across two or more subsystems.
* ``no_named_supplier``: parts needed for a milestone with no real supplier yet.
* ``agent_owned_limits``: numeric limits owned by an agent, i.e. numbers no human has accepted.
* ``questioned_limits``: limits under question that designs are still checked against.

Slack = weeks until the milestone minus the part's lead time. It ignores integration and test time, so the real
slack is smaller. Unknown lead times are reported as unknown, never filled in.
"""
from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional

from .store import ItemStore
from .units import convert


def _weeks_left(milestone, today: datetime.date) -> Optional[float]:
    d = milestone.values.get("target_date")
    return None if not d else (datetime.date.fromisoformat(d) - today).days / 7.0


def _lead_weeks(part) -> Optional[float]:
    q = part.values.get("lead_time")
    return None if not q else convert(q["value"], q["unit"], "wk")


def _round(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(x, 1)


def _real_suppliers(store: ItemStore, part_id: str, items: Dict[str, Any]) -> List[str]:
    return sorted(ln.target_id for ln in store.list_links(source_id=part_id, rel_type="candidate_supplier")
                  if items[ln.target_id].values.get("role") != "placeholder")


def _needed(store: ItemStore, items: Dict[str, Any], today: datetime.date):
    """(part, milestone, weeks_left) for every baseline part needed for a dated milestone."""
    for ln in store.list_links(rel_type="needed_for"):
        part, ms = items[ln.source_id], items[ln.target_id]
        weeks = _weeks_left(ms, today)
        if part.values.get("baseline") and weeks is not None:
            yield part, ms, weeks


def questions_to_close_first(store: ItemStore, today: datetime.date) -> List[Dict[str, Any]]:
    items = {it.id: it for it in store.list_items()}
    onto = store.ontology
    groups: Dict[tuple, List[Dict[str, Any]]] = {}
    for part, ms, weeks in _needed(store, items, today):
        for ln in store.list_links(source_id=part.id, rel_type="blocked_by"):
            q = items[ln.target_id]
            if not onto.is_open(q.values):
                continue
            lead = _lead_weeks(part)
            groups.setdefault((ms.id, q.id), []).append(
                {"part": part.id, "lead_wk": _round(lead), "slack_wk": None if lead is None else weeks - lead,
                 "reason": (ln.metadata or {}).get("reason")})
    out = []
    for (ms_id, q_id), parts in groups.items():
        known = [p["slack_wk"] for p in parts if p["slack_wk"] is not None]
        out.append({"milestone": ms_id, "question": q_id, "question_name": items[q_id].name,
                    "slack_wk": _round(min(known)) if known else None,
                    "blocks": [f"{p['part']} ({'unknown' if p['lead_wk'] is None else p['lead_wk']} wk lead)"
                               for p in sorted(parts, key=lambda p: p["part"])]})
    return sorted(out, key=lambda r: (r["slack_wk"] is None, r["slack_wk"] or 0.0, r["milestone"], r["question"]))


def longest_leads(store: ItemStore, today: datetime.date, limit: int = 10) -> List[Dict[str, Any]]:
    items = {it.id: it for it in store.list_items()}
    onto = store.ontology
    rows: Dict[str, Dict[str, Any]] = {}
    for part, ms, weeks in _needed(store, items, today):
        lead = _lead_weeks(part)
        if lead is None:
            continue
        slack = weeks - lead
        if part.id in rows and rows[part.id]["slack_wk"] <= slack:
            continue
        rows[part.id] = {"part": part.id, "name": part.name, "lead_wk": _round(lead), "milestone": ms.id,
                         "slack_wk": _round(slack),
                         "blocked_by": sorted(ln.target_id for ln in store.list_links(source_id=part.id,
                                                                                      rel_type="blocked_by")
                                              if onto.is_open(items[ln.target_id].values)),
                         "suppliers": len(_real_suppliers(store, part.id, items))}
    return sorted(rows.values(), key=lambda r: (-r["lead_wk"], r["part"]))[:limit]


def requirements_without_test(store: ItemStore) -> List[Dict[str, Any]]:
    verified = {ln.target_id for ln in store.list_links(rel_type="verifies")}
    return [{"requirement": r.id, "status": r.values.get("status"), "text": (r.values.get("text") or "")[:90]}
            for r in store.list_items("Requirement")
            if "test" in (r.values.get("verification") or []) and r.id not in verified]


def supplier_concentration(store: ItemStore, min_subsystems: int = 2) -> List[Dict[str, Any]]:
    """Suppliers across several subsystems. A part may sit inside an assembly, so part_of is followed recursively."""
    rows = store.con.execute(
        """WITH RECURSIVE up(part, node) AS (
               SELECT source_id, target_id FROM links WHERE rel_type = 'part_of'
               UNION
               SELECT up.part, l.target_id FROM up JOIN links l ON l.source_id = up.node AND l.rel_type = 'part_of')
           SELECT s.target_id AS org, up.part AS part, up.node AS subsystem
           FROM links s JOIN up ON up.part = s.source_id
           JOIN items sub ON sub.id = up.node AND sub.type_id = 'Subsystem'
           WHERE s.rel_type = 'candidate_supplier'""").fetchall()
    items = {it.id: it for it in store.list_items("Organization")}
    by_org: Dict[str, Dict[str, set]] = {}
    for r in rows:
        if items[r["org"]].values.get("role") == "placeholder":
            continue
        e = by_org.setdefault(r["org"], {"subsystems": set(), "parts": set()})
        e["subsystems"].add(r["subsystem"])
        e["parts"].add(r["part"])
    out = [{"supplier": o, "name": items[o].name, "subsystems": sorted(e["subsystems"]), "parts": len(e["parts"])}
           for o, e in by_org.items() if len(e["subsystems"]) >= min_subsystems]
    return sorted(out, key=lambda r: (-len(r["subsystems"]), -r["parts"], r["supplier"]))


def no_named_supplier(store: ItemStore) -> List[Dict[str, Any]]:
    items = {it.id: it for it in store.list_items()}
    out = []
    for ln in store.list_links(rel_type="needed_for"):
        part = items[ln.source_id]
        if part.values.get("baseline") and not _real_suppliers(store, part.id, items):
            out.append({"milestone": ln.target_id, "part": part.id, "name": part.name,
                        "price": part.values.get("cost_evidence", "unknown")})
    return sorted(out, key=lambda r: (r["milestone"], r["part"]))


def _limit_text(r) -> str:
    lim = r.values["limit"]
    return f"{r.id} {lim['op']} {lim['value']:g} {lim['unit']}"


def agent_owned_limits(store: ItemStore) -> List[Dict[str, Any]]:
    return [{"requirement": r.id, "limit": _limit_text(r), "owner": r.values.get("owner"),
             "finding": "owned by an agent: no human has accepted this number"}
            for r in store.list_items("Requirement")
            if r.values.get("limit") and r.values.get("owner_kind") == "agent"]


def questioned_limits(store: ItemStore) -> List[Dict[str, Any]]:
    return [{"requirement": r.id, "limit": _limit_text(r), "question": r.values.get("question"),
             "finding": "under question, but designs are still checked against it"}
            for r in store.list_items("Requirement")
            if r.values.get("limit") and r.values.get("disposition") == "question"]


def hunt(store: ItemStore, today: datetime.date) -> Dict[str, List[Dict[str, Any]]]:
    """Run every query. The result is ordered the way a program review would read it."""
    return {"questions_to_close_first": questions_to_close_first(store, today),
            "longest_leads": longest_leads(store, today),
            "requirements_without_test": requirements_without_test(store),
            "supplier_concentration": supplier_concentration(store),
            "no_named_supplier": no_named_supplier(store),
            "agent_owned_limits": agent_owned_limits(store),
            "questioned_limits": questioned_limits(store)}


def format_findings(findings: Dict[str, List[Dict[str, Any]]]) -> str:
    lines = []
    for name, rows in findings.items():
        lines.append(f"== {name} ({len(rows)}) ==")
        for r in rows:
            lines.append("  " + " | ".join(f"{k}={v}" for k, v in r.items()))
    return "\n".join(lines)
