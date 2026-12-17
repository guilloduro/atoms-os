"""Ontology checks and exact units: anything that does not fit is refused, with every reason listed."""
from __future__ import annotations

import json
from fractions import Fraction

import pytest

from atoms_os.record import Ontology, OntologyError, PROGRAM, program_ontology, validate
from atoms_os.record.units import UnitError, convert, convert_exact, kind

from record_helpers import bundle, requirement

OWNED = dict(limit={"op": "<=", "value": 6, "unit": "kg"}, owner="lead", owner_kind="human", reason="weight class")


# ---------------------------------------------------------------- the ontology itself

def test_starter_ontology_loads_and_hash_ignores_key_order():
    a = program_ontology()
    b = Ontology.from_dict(json.loads(json.dumps(PROGRAM, sort_keys=True)))
    assert a.sha256() == b.sha256()
    assert "Requirement" in a.objects and "blocked_by" in a.links


def test_ontology_round_trips_through_a_json_file(tmp_path):
    p = tmp_path / "onto.json"
    p.write_text(json.dumps(PROGRAM), encoding="utf-8")
    assert Ontology.load(p).sha256() == program_ontology().sha256()


@pytest.mark.parametrize("patch, message", [
    (lambda s: s["links"]["verifies"].update({"to": ["Nothing"]}), "unknown object type 'Nothing'"),
    (lambda s: s["objects"]["Test"]["fields"].update({"x": {"type": "colour"}}), "type must be one of"),
    (lambda s: s["objects"]["Test"]["fields"].update({"x": {"type": "enum"}}), "non-empty list of values"),
    (lambda s: s["objects"]["Test"]["fields"].update({"x": {"type": "text", "requires_with": ["y"]}}),
     "undeclared field 'y'"),
    (lambda s: s["links"]["verifies"].update({"impact": "sideways"}), "impact must be one of"),
    (lambda s: s["objects"]["Test"].update({"prefix": "REQ"}), "prefix 'REQ' already used"),
    (lambda s: s["objects"]["Part"]["fields"]["mass"].update({"kind": "happiness"}), "unknown kind"),
    (lambda s: s.update({"objects": {}}), "non-empty 'objects'"),
])
def test_malformed_ontology_is_refused(patch, message):
    spec = json.loads(json.dumps(PROGRAM))
    patch(spec)
    with pytest.raises(OntologyError, match=message):
        Ontology.from_dict(spec)


# ---------------------------------------------------------------- items

def test_numeric_limit_needs_owner_owner_kind_and_reason():
    onto = program_ontology()
    errors = onto.check_item("Requirement", requirement(limit={"op": ">=", "value": 30, "unit": "min"}))
    assert len(errors) == 1
    assert "limit is set but owner, owner_kind, reason are missing" in errors[0]
    errors = onto.check_item("Requirement", requirement(limit={"op": ">=", "value": 30, "unit": "min"},
                                                        owner="lead", reason="  "))
    assert "owner_kind, reason are missing" in errors[0]  # whitespace is not a reason
    assert onto.check_item("Requirement", requirement(**OWNED)) == []
    assert onto.check_item("Requirement", requirement()) == []  # no number yet, so no owner needed yet


def test_zero_is_a_value_not_a_missing_one():
    onto = program_ontology()
    errors = onto.check_item("Requirement", requirement(limit={"op": ">=", "value": 0, "unit": "kg"}))
    assert errors and "owner" in errors[0]


@pytest.mark.parametrize("values, message", [
    ({"text": "x"}, "missing status"),
    (requirement(colour="red"), "unknown field 'colour'"),
    (requirement(status="maybe"), "status value 'maybe' not in"),
    (requirement(verification="test"), "must be a list"),
    (requirement(verification=["test", "vibes"]), "value 'vibes' not in"),
    (requirement(**{**OWNED, "limit": {"value": 6, "unit": "kg"}}), "needs an operator"),
    (requirement(**{**OWNED, "limit": {"op": "<=", "value": "six", "unit": "kg"}}), "finite number"),
    (requirement(**{**OWNED, "limit": {"op": "<=", "value": 6, "unit": "stone"}}), "unknown unit 'stone'"),
    (requirement(**{**OWNED, "limit": {"op": "<=", "value": 6, "unit": "kg", "note": 1}}), "unexpected keys"),
    (requirement(**{**OWNED, "owner_kind": "robot"}), "owner_kind value 'robot'"),
])
def test_item_values_are_checked(values, message):
    errors = program_ontology().check_item("Requirement", values, "REQ-X")
    assert any(message in e for e in errors), errors


def test_field_types_quantity_kind_bool_number_date():
    onto = program_ontology()
    part = {"kind": "part", "baseline": True}
    assert onto.check_item("Part", {**part, "mass": {"value": 2, "unit": "g"}}) == []
    assert "time unit, expected a mass unit" in onto.check_item("Part", {**part, "mass": {"value": 2, "unit": "h"}})[0]
    assert "true or false" in onto.check_item("Part", {**part, "baseline": "yes"})[0]
    assert "finite number" in onto.check_item("Part", {**part, "unit_cost": float("nan"),
                                                       "cost_evidence": "estimate"})[0]
    assert "finite number" in onto.check_item("Part", {**part, "unit_cost": True, "cost_evidence": "estimate"})[0]
    assert "lead_evidence is missing" in onto.check_item("Part", {**part, "lead_time": {"value": 3, "unit": "wk"}})[0]
    assert "ISO date" in onto.check_item("Milestone", {"basis": "b", "target_date": "next spring"})[0]
    assert "unknown object type" in onto.check_item("Spaceship", {})[0]


def test_is_open_by_status_or_tbd_marker():
    onto = program_ontology()
    assert onto.is_open({"status": "open"})
    assert onto.is_open({"status": "agreed", "text": "up to [TBD] m/s"})
    assert not onto.is_open({"status": "decided", "text": "done"})


# ---------------------------------------------------------------- links and bundles

def test_links_are_checked():
    onto = program_ontology()
    assert onto.check_link("verifies", "Test", "Requirement") == []
    assert "not allowed from Part to Requirement" in onto.check_link("verifies", "Part", "Requirement")[0]
    assert "unknown link type" in onto.check_link("likes", "Part", "Part")[0]
    errors = onto.check_link("blocked_by", "Part", "Decision", {"reason": "waits"})
    assert errors == ["blocked_by: missing basis"]
    assert "unknown property 'mood'" in onto.check_link("verifies", "Test", "Requirement", {"mood": "x"})[0]


def test_example_bundle_fits():
    b = bundle()
    assert validate(program_ontology(), b["items"], b["links"]) == []


def test_bundle_errors_are_all_reported():
    b = bundle()
    b["items"].append(dict(b["items"][0]))  # duplicate id
    b["links"] += [
        {"source": "PRT-01", "rel": "part_of", "target": "SUB-99"},       # dangling end
        {"source": "PRT-01", "rel": "part_of", "target": "PRT-01"},       # self link
        {"source": "TST-01", "rel": "verifies", "target": "REQ-01"},      # duplicate link
        {"source": "SUB-01", "rel": "part_of", "target": "PRT-01"},       # wrong endpoint type
        {"source": "PRT-05", "rel": "part_of", "target": "PRT-03"},       # closes a cycle
    ]
    errors = validate(program_ontology(), b["items"], b["links"])
    for msg in ("duplicate id", "missing end SUB-99", "cannot link to itself", "duplicate link",
                "not allowed from Subsystem to Part", "close a cycle of part_of"):
        assert any(msg in e for e in errors), (msg, errors)


# ---------------------------------------------------------------- units

def test_units_convert_exactly():
    assert convert_exact(1, "km/h", "m/s") == Fraction(5, 18)
    assert convert(0.1, "kg", "g") == 100.0  # 0.1 read as a decimal, so no binary rounding error
    assert convert(14, "wk", "d") == 98.0
    assert convert(1, "kWh", "J") == 3.6e6
    assert kind("Hz") == "frequency"


def test_units_refuse_wrong_kind_unknown_unit_and_booleans():
    with pytest.raises(UnitError, match="wrong kind"):
        convert(1, "kg", "m")
    with pytest.raises(UnitError, match="unknown unit"):
        convert(1, "degC", "K")
    with pytest.raises(UnitError, match="boolean"):
        convert(True, "kg", "g")
