"""A starter ontology for a hardware program: requirements, parts, suppliers, tests, decisions and milestones.

It is a plain dict, so a project can copy it, change it and keep its own version under review. The bottleneck
queries in ``queries.py`` read the type and link names used here.

Rules it encodes, each refused at write time:

* A requirement's numeric ``limit`` needs an ``owner``, an ``owner_kind`` (human or agent) and a ``reason``.
* A requirement carries a ``disposition`` (keep / question / delete) so questioning a requirement is recorded,
  not only discussed.
* A part's ``lead_time`` needs ``lead_evidence`` (estimate or quoted); unknown lead times stay empty, never guessed.
* ``blocked_by`` links need a reason and a basis: why the part waits on that question, and how we know.
* ``derives_from`` and ``part_of`` cannot form cycles.
"""
from __future__ import annotations

from typing import Any, Dict

from .ontology import Ontology

PROGRAM: Dict[str, Any] = {
    "name": "hardware-program",
    "version": 1,
    "open": {"field": "status", "values": ["open", "pending"], "text_field": "text", "text_markers": ["[TBD"]},
    "objects": {
        "Program": {"prefix": "PRG", "fields": {
            "goal": {"type": "text", "required": True}}},
        "Objective": {"prefix": "OBJ", "fields": {
            "text": {"type": "text", "required": True},
            "source": {"type": "text", "required": True}}},
        "Requirement": {"prefix": "REQ", "fields": {
            "text": {"type": "text", "required": True},
            "status": {"type": "enum", "values": ["open", "pending", "agreed", "closed"], "required": True},
            "verification": {"type": "enum", "multi": True, "required": True,
                             "values": ["test", "analysis", "inspection", "demonstration"]},
            "source": {"type": "text", "required": True},
            "limit": {"type": "limit", "requires_with": ["owner", "owner_kind", "reason"]},
            "owner": {"type": "text"},
            "owner_kind": {"type": "enum", "values": ["human", "agent"]},
            "reason": {"type": "text"},
            "disposition": {"type": "enum", "values": ["keep", "question", "delete"]},
            "question": {"type": "text"}}},
        "Decision": {"prefix": "DEC", "fields": {
            "text": {"type": "text", "required": True},
            "status": {"type": "enum", "values": ["open", "pending", "decided"], "required": True},
            "date": {"type": "date"},
            "decided_by": {"type": "text", "requires_with": ["date"]},
            "source": {"type": "text", "required": True}}},
        "Subsystem": {"prefix": "SUB", "fields": {
            "description": {"type": "text"}}},
        "Part": {"prefix": "PRT", "fields": {
            "kind": {"type": "enum", "values": ["part", "service"], "required": True},
            "baseline": {"type": "bool", "required": True},
            "mass": {"type": "quantity", "kind": "mass"},
            "lead_time": {"type": "quantity", "kind": "time", "requires_with": ["lead_evidence"]},
            "lead_evidence": {"type": "enum", "values": ["estimate", "quoted"]},
            "unit_cost": {"type": "number", "requires_with": ["cost_evidence"]},
            "cost_evidence": {"type": "enum", "values": ["sourced", "estimate", "quote-needed"]}}},
        "Organization": {"prefix": "ORG", "fields": {
            "role": {"type": "enum", "required": True,
                     "values": ["supplier", "manufacturer", "distributor", "test", "us", "placeholder"]}}},
        "Milestone": {"prefix": "MS", "fields": {
            "target_date": {"type": "date"},
            "basis": {"type": "text", "required": True}}},
        "Test": {"prefix": "TST", "fields": {
            "procedure": {"type": "text", "required": True},
            "status": {"type": "enum", "values": ["planned", "running", "passed", "failed"], "required": True}}},
    },
    "links": {
        "of": {"from": ["Objective", "Subsystem"], "to": ["Program"]},
        "derives_from": {"from": ["Requirement"], "to": ["Requirement", "Objective", "Program"],
                         "acyclic": True, "impact": "to_source"},
        "allocated_to": {"from": ["Requirement"], "to": ["Subsystem"]},
        "part_of": {"from": ["Part"], "to": ["Subsystem", "Part"], "acyclic": True,
                    "impact": "to_target", "impact_fields": ["mass"]},
        "addresses": {"from": ["Part"], "to": ["Requirement"], "impact": "to_source"},
        "verifies": {"from": ["Test"], "to": ["Requirement"], "impact": "to_source"},
        "tests": {"from": ["Test"], "to": ["Part"], "impact": "to_source"},
        "candidate_supplier": {"from": ["Part"], "to": ["Organization"]},
        "needed_for": {"from": ["Part"], "to": ["Milestone"]},
        "concerns": {"from": ["Decision"], "to": ["Requirement"], "impact": "to_target"},
        "blocked_by": {"from": ["Part"], "to": ["Requirement", "Decision"],
                       "props": {"reason": {"type": "text", "required": True},
                                 "basis": {"type": "text", "required": True}}},
    },
}


def program_ontology() -> Ontology:
    """The starter ontology, checked."""
    return Ontology.from_dict(PROGRAM)
