"""Routing: which kind a request is, who does it, on which model and effort, at which priority. From rules.json only.

The rules file is versioned (``"version"``) and the version is stamped on every routing event, so any routing decision
in the log can be traced to the exact rules that made it. A language model may propose a kind for a request the rules
cannot place (kind ``triage``), but code checks the proposal against the rules file before anything changes; that
runner is not part of this module (see docs/agents.md, "next").

rules.json fields used here::

    version      integer, bumped on every change
    kinds        {kind: {assignee, model, effort, priority, keywords: [regex, ...]}}; must include "triage"
    prefixes     {"title prefix": kind}: an explicit prefix decides the kind
    priority     {from_a_person: int, urgent_words: [regex], later_words: [regex], range: [low, high] (default [1, 5])}
    models       [model, ...]: the models a request or an agent may use
    efforts      [effort, ...] (default low, medium, high)
    default_model  the model a new agent gets when the hire names none
    sizes        {kind: typical size in rough agent-hours, "default": ...}  (used by the work order)
    approval     {approvers: [member names], auto_approve: false}
    probation    {min_scored_jobs, min_average}
    departments  [{id, ...}]  (checked by the roster)
"""
from __future__ import annotations

import json
import re
from pathlib import Path


def load_rules(path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


DEFAULT_PRIORITY_RANGE = (1, 5)
DEFAULT_EFFORTS = ("low", "medium", "high")


def priority_range(rule_set: dict) -> tuple[int, int]:
    """The lowest and highest priority the rules allow: ``priority.range``, default 1..5."""
    lo, hi = (rule_set.get("priority") or {}).get("range", DEFAULT_PRIORITY_RANGE)
    return int(lo), int(hi)


def clamp_priority(priority, rule_set: dict) -> int:
    lo, hi = priority_range(rule_set)
    return max(lo, min(hi, int(priority)))


def efforts(rule_set: dict) -> tuple[str, ...]:
    return tuple(rule_set.get("efforts") or DEFAULT_EFFORTS)


def _routed(kind: str, spec: dict, priority: int, hits: int, rule_set: dict, **extra) -> dict:
    return {"kind": kind, "assignee": spec["assignee"], "model": spec["model"], "effort": spec["effort"],
            "priority": clamp_priority(priority, rule_set), "hits": hits, "rules_version": rule_set["version"], **extra}


def classify(text: str, by_kind: str, rule_set: dict) -> dict:
    """Kind, assignee, model, effort and priority of a request, from the rules only.

    An explicit title prefix decides first. Otherwise the kind whose keyword patterns match most often wins (ties: the
    earlier kind in the file). No match: ``triage``. A request from a person gets ``priority.from_a_person`` on top;
    urgent words add one step, later words remove one; the result is clamped to ``priority.range``."""
    t = text.lower()
    pr = rule_set["priority"]
    for prefix, kind in rule_set.get("prefixes", {}).items():
        if kind and t.startswith(prefix):
            spec = rule_set["kinds"][kind]
            p = spec["priority"] + (pr["from_a_person"] if by_kind == "human" else 0)
            return _routed(kind, spec, p, 0, rule_set, prefix=prefix)
    best, best_hits = None, 0
    for kind, spec in rule_set["kinds"].items():
        hits = sum(len(re.findall(p, t)) for p in spec.get("keywords", []))
        if hits > best_hits:
            best, best_hits = kind, hits
    kind = best or "triage"
    spec = rule_set["kinds"][kind]
    p = spec["priority"]
    if by_kind == "human":
        p += pr["from_a_person"]
    if any(re.search(w, t) for w in pr.get("urgent_words", [])):
        p += 1
    if any(re.search(w, t) for w in pr.get("later_words", [])):
        p -= 1
    return _routed(kind, spec, p, best_hits, rule_set)


def approvers(rule_set: dict) -> list[str]:
    """Who may approve a request: ``approval.approvers``. Every request, whoever created it, waits for one of them."""
    return list(rule_set["approval"]["approvers"])


def dispatcher(rule_set: dict) -> str:
    """The member who triages what the rules cannot place: the assignee of kind ``triage``."""
    return rule_set["kinds"]["triage"]["assignee"]


def evaluate_routing(cases: list[dict], rule_set: dict, router=None) -> dict:
    """Score a router against labelled cases ``{id, title, text, expected_kind}`` by exact match of the kind.

    router(case, rule_set) -> kind; default: the deterministic rules (:func:`classify` as a person's request). Cases
    labelled ``triage`` are skipped: they test the absence of a rule, not routing. Note that rules tuned on the same
    cases score optimistically; keep a held-out set."""
    router = router or (lambda c, rs: classify(c["title"] + "\n" + c["text"], "human", rs)["kind"])
    rows = [{"id": c["id"], "expected": c["expected_kind"], "got": router(c, rule_set)}
            for c in cases if c["expected_kind"] != "triage"]
    correct = sum(r["got"] == r["expected"] for r in rows)
    return {"rules_version": rule_set["version"], "cases": len(rows), "correct": correct,
            "accuracy": correct / len(rows) if rows else None, "rows": rows}
