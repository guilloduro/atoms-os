"""Branches, impact walk, bottleneck queries and the example demo, on the synthetic drone program."""
from __future__ import annotations

import datetime

import pytest

from atoms_os.record import Item, ItemStore, Ontology, RecordRefused
from atoms_os.record.branches import (compare_baselines, conflicts, diff, discard, list_baselines, list_branches,
                                      materialize, merge, open_branch, propose, revert_baseline, update_from_base)
from atoms_os.record.impact import impact_of, impact_of_branch, walk
from atoms_os.record import queries

from record_helpers import AGENT, HUMAN, drone_store

LIMIT35 = {"op": ">=", "value": 35, "unit": "min"}
EXPECTED_UNLINK_AFFECTED = {"REQ-05": ["REQ-02", "REQ-05"], "PRT-03": ["REQ-02", "REQ-05", "PRT-03"]}
TODAY = datetime.date(2026, 12, 1)


@pytest.fixture
def store():
    s = drone_store()
    yield s
    s.close()


# ---------------------------------------------------------------- branches

def test_proposals_are_checked_but_invisible_on_the_baseline(store):
    b = open_branch(store, "longer endurance", **AGENT)
    propose(store, b, "update", {"id": "REQ-01", "values": {"limit": LIMIT35}}, **AGENT)
    new = propose(store, b, "create", {"type": "Test", "name": "Gust test",
                                       "values": {"procedure": "Fan rig", "status": "planned"}}, **AGENT)
    propose(store, b, "link", {"source": new["id"], "target": "REQ-04", "rel": "verifies"}, **AGENT)
    assert store.get_item("REQ-01").values["limit"]["value"] == 30
    assert store.get_item(new["id"]) is None
    with materialize(store, b) as mem:
        assert mem.get_item("REQ-01").values["limit"]["value"] == 35
        assert mem.get_item(new["id"]).name == "Gust test"
    d = diff(store, b)
    assert [c["id"] for c in d["changed"]] == ["REQ-01"]
    assert [a["id"] for a in d["added"]] == [new["id"]]
    assert d["links_added"] == [[new["id"], "verifies", "REQ-04"]]


def test_invalid_proposal_is_refused_and_not_stored(store):
    b = open_branch(store, "bad", **AGENT)
    with pytest.raises(RecordRefused, match="owner"):
        propose(store, b, "create", {"type": "Requirement", "name": "Payload", "values": {
            "text": "Carry 2 kg", "status": "agreed", "verification": ["test"], "source": "s",
            "limit": {"op": ">=", "value": 2, "unit": "kg"}}}, **AGENT)
    with pytest.raises(RecordRefused, match="unknown operation"):
        propose(store, b, "teleport", {"id": "REQ-01"}, **AGENT)
    assert list_branches(store)[0]["ops"] == 0


def test_only_a_person_merges_with_a_reason(store):
    b = open_branch(store, "longer endurance", **AGENT)
    propose(store, b, "update", {"id": "REQ-01", "values": {"limit": LIMIT35}}, **AGENT)
    with pytest.raises(RecordRefused, match="only a person"):
        merge(store, b, reason="fine", **AGENT)
    with pytest.raises(RecordRefused, match="say why"):
        merge(store, b, reason=" ", reviewed=diff(store, b)["digest"], **HUMAN)
    bl = merge(store, b, reason="accepted at review", reviewed=diff(store, b)["digest"], **HUMAN)
    assert bl == "BL-001" and store.get_item("REQ-01").values["limit"]["value"] == 35
    upd = [r for r in store.get_history("REQ-01") if r.action == "update_item"][-1]
    assert upd.actor_type == "agent" and b in upd.reason and "accepted at review" in upd.reason
    assert store.get_history(b)[-1].action == "merge_branch"
    with pytest.raises(RecordRefused, match="merged"):
        propose(store, b, "update", {"id": "REQ-01", "values": {"limit": LIMIT35}}, **AGENT)
    assert store.verify_log()[0]


def test_baseline_change_blocks_merge_until_updated_from_base(store):
    b = open_branch(store, "longer endurance", **AGENT)
    propose(store, b, "update", {"id": "REQ-01", "values": {"limit": LIMIT35}}, **AGENT)
    store.update_item("REQ-01", {"reason": "Reserve set by the flight-test team."}, reason="clarify", **HUMAN)
    assert conflicts(store, b) == ["REQ-01"]
    with pytest.raises(RecordRefused, match="conflict"):
        merge(store, b, reason="ok", reviewed=diff(store, b)["digest"], **HUMAN)
    update_from_base(store, b, **HUMAN)
    assert conflicts(store, b) == []
    merge(store, b, reason="ok after rebase", reviewed=diff(store, b)["digest"], **HUMAN)
    assert store.get_item("REQ-01").values["reason"] == "Reserve set by the flight-test team."


def test_link_added_to_a_touched_item_counts_as_a_conflict(store):
    b = open_branch(store, "retest", **AGENT)
    propose(store, b, "unlink", {"source": "TST-02", "target": "REQ-02", "rel": "verifies"}, **AGENT)
    store.add_link("TST-01", "REQ-02", "verifies", reason="endurance flight also weighs in", **HUMAN)
    assert conflicts(store, b) == ["REQ-02"]


def test_merge_refused_if_the_result_would_not_be_clean(store, monkeypatch):
    b = open_branch(store, "x", **HUMAN)
    propose(store, b, "update", {"id": "PRT-01", "values": {"unit_cost": 400}}, **HUMAN)
    monkeypatch.setattr(ItemStore, "check_all", lambda self: ["Part PRT-01: injected error"])
    with pytest.raises(RecordRefused, match="unclean"):
        merge(store, b, reason="ok", reviewed=diff(store, b)["digest"], **HUMAN)
    assert store.get_item("PRT-01").values["unit_cost"] == 420


def test_update_from_base_refuses_a_change_that_no_longer_applies(store):
    b = open_branch(store, "link arm test", **AGENT)
    propose(store, b, "link", {"source": "TST-01", "target": "PRT-03", "rel": "tests"}, **AGENT)
    store.delete_item("PRT-03", reason="arm merged into the frame", **HUMAN)
    with pytest.raises(RecordRefused, match="does not exist"):
        update_from_base(store, b, **HUMAN)


def test_baselines_compare_and_revert_as_a_branch(store):
    b = open_branch(store, "longer endurance", **AGENT)
    propose(store, b, "update", {"id": "REQ-01", "values": {"limit": LIMIT35}, "name": "Endurance"}, **AGENT)
    propose(store, b, "unlink", {"source": "TST-02", "target": "REQ-02", "rel": "verifies"}, **AGENT)
    bl = merge(store, b, reason="accepted", reviewed=diff(store, b)["digest"], **HUMAN)
    assert list_baselines(store)[0]["revertible"]
    rb = revert_baseline(store, bl, **HUMAN)
    assert store.get_item("REQ-01").values["limit"]["value"] == 35  # nothing changes before the merge
    merge(store, rb, reason="roll back", reviewed=diff(store, rb)["digest"], **HUMAN)
    r = store.get_item("REQ-01")
    assert (r.values["limit"]["value"], r.name) == (30, "Flight endurance")
    assert store.list_links("TST-02", "REQ-02", "verifies")
    cmp = compare_baselines(store, bl, "BL-002")
    assert [c["id"] for c in cmp["changed"]] == ["REQ-01"] and cmp["links_added"] == [["TST-02", "verifies", "REQ-02"]]


def test_delete_makes_a_baseline_not_revertible(store):
    b = open_branch(store, "drop weigh-in", **HUMAN)
    propose(store, b, "delete", {"id": "TST-02"}, **HUMAN)
    bl = merge(store, b, reason="covered by the endurance test", reviewed=diff(store, b)["digest"], **HUMAN)
    assert not list_baselines(store)[0]["revertible"]
    with pytest.raises(RecordRefused, match="cannot be reverted"):
        revert_baseline(store, bl, **HUMAN)


def test_discard_closes_a_branch(store):
    b = open_branch(store, "idea", **AGENT)
    discard(store, b, **AGENT)
    assert list_branches(store)[0]["status"] == "discarded"
    with pytest.raises(RecordRefused, match="discarded"):
        merge(store, b, reason="r", reviewed=diff(store, b)["digest"], **HUMAN)


# ---------------------------------------------------------------- impact

def test_requirement_change_reaches_derived_tests_and_parts_with_paths(store):
    got = {a["id"]: a for a in impact_of(store, "REQ-01", ["limit"])}
    assert set(got) == {"REQ-03", "TST-01", "PRT-02", "PRT-01"}
    assert got["PRT-01"]["path"] == ["REQ-01", "REQ-03", "PRT-01"]
    assert got["REQ-03"]["why"] == "REQ-03 derives_from REQ-01"


def test_mass_rolls_up_the_assembly_other_fields_do_not(store):
    got = {a["id"]: a["path"] for a in impact_of(store, "PRT-03", ["mass"])}
    assert got == {"PRT-05": ["PRT-03", "PRT-05"], "SUB-01": ["PRT-03", "PRT-05", "SUB-01"]}
    assert impact_of(store, "PRT-03", ["lead_time"]) == []
    assert impact_of(store, "PRT-01", ["unit_cost"]) == [
        {"id": "TST-01", "name": "Endurance flight with 2 kg payload", "type": "Test",
         "why": "TST-01 tests PRT-01", "path": ["PRT-01", "TST-01"]}]


def test_impact_of_a_branch_includes_removed_items_neighbours(store):
    b = open_branch(store, "drop endurance test", **AGENT)
    propose(store, b, "delete", {"id": "TST-01"}, **AGENT)
    rep = impact_of_branch(store, b)
    # Deleting the test removes its links, so both ends of each link count as changed ...
    assert rep["causes"] == {"TST-01": ["link", "link:tests", "link:verifies", "removed"],
                             "REQ-01": ["link", "link:verifies"], "PRT-01": ["link", "link:tests"]}
    # ... and the walk continues from them: what derives from REQ-01, what else addresses it.
    got = {a["id"]: a["path"] for a in rep["affected"]}
    assert got == {"PRT-02": ["REQ-01", "PRT-02"], "REQ-03": ["REQ-01", "REQ-03"]}


def test_walk_terminates_on_cycles_and_lists_each_item_once():
    onto = Ontology.from_dict({"objects": {"Node": {"prefix": "N"}},
                               "links": {"touches": {"from": ["Node"], "to": ["Node"], "impact": "both"}}})
    with ItemStore(":memory:") as s:
        s.set_ontology(onto, reason="ring", **HUMAN)
        for i in range(1, 6):
            s.create_item(Item("", "Node", f"n{i}"), reason="ring", **HUMAN)
        for i in range(1, 6):
            s.add_link(f"N-0{i}", f"N-0{i % 5 + 1}", "touches", reason="ring", **HUMAN)
        out = walk(s, {"N-01": {"x"}})
        assert sorted(a["id"] for a in out) == ["N-02", "N-03", "N-04", "N-05"]
        assert max(len(a["path"]) for a in out) == 3  # shortest way round the ring


def test_moving_a_part_between_assemblies_rolls_up_both_sides(store):
    b = open_branch(store, "arm straight onto the airframe", **HUMAN)
    propose(store, b, "unlink", {"source": "PRT-03", "target": "PRT-05", "rel": "part_of"}, **HUMAN)
    propose(store, b, "link", {"source": "PRT-03", "target": "SUB-04", "rel": "part_of"}, **HUMAN)
    rep = impact_of_branch(store, b)
    assert {"PRT-03", "PRT-05", "SUB-04"} <= set(rep["changed"])
    assert {a["id"]: a["path"] for a in rep["affected"]} == {"SUB-01": ["PRT-05", "SUB-01"]}


# ---------------------------------------------------------------- queries

def test_bottleneck_queries_on_the_example(store):
    q = queries.questions_to_close_first(store, TODAY)
    assert [(r["question"], r["slack_wk"]) for r in q] == [("REQ-04", -1.1), ("DEC-01", 2.9)]
    assert [r["part"] for r in queries.longest_leads(store, TODAY)] == ["PRT-02", "PRT-01", "PRT-03", "PRT-04"]
    assert [r["requirement"] for r in queries.requirements_without_test(store)] == ["REQ-03", "REQ-04", "REQ-05"]
    assert [(r["supplier"], r["subsystems"]) for r in queries.supplier_concentration(store)] == [
        ("ORG-02", ["SUB-02", "SUB-04"])]
    assert [r["part"] for r in queries.no_named_supplier(store)] == ["PRT-04"]
    assert [r["requirement"] for r in queries.agent_owned_limits(store)] == ["REQ-03"]
    assert [r["requirement"] for r in queries.questioned_limits(store)] == ["REQ-05"]


def test_supplier_concentration_follows_nested_assemblies(store):
    store.add_link("PRT-06", "ORG-03", "candidate_supplier", reason="second source", **HUMAN)
    rows = {r["supplier"]: r["subsystems"] for r in queries.supplier_concentration(store)}
    assert rows["ORG-03"] == ["SUB-01", "SUB-04"]  # the arm reaches SUB-01 through the frame assembly


def test_unknown_lead_time_is_reported_not_guessed(store):
    store.update_item("PRT-01", {"lead_time": None, "lead_evidence": None}, reason="quote withdrawn", **HUMAN)
    q = queries.questions_to_close_first(store, TODAY)
    assert q[-1] == {"milestone": "MS-01", "question": "DEC-01", "question_name": "Battery cell chemistry",
                     "slack_wk": None, "blocks": ["PRT-01 (unknown wk lead)"]}
    store.update_item("DEC-01", {"status": "decided", "date": "2026-12-01", "decided_by": "lead"},
                      reason="LiPo chosen", **HUMAN)
    assert [r["question"] for r in queries.questions_to_close_first(store, TODAY)] == ["REQ-04"]


# ---------------------------------------------------------------- example

def test_demo_runs_and_writes_nothing(tmp_path, monkeypatch, capsys):
    import importlib.util
    from record_helpers import EXAMPLE
    monkeypatch.chdir(tmp_path)
    spec = importlib.util.spec_from_file_location("record_demo", EXAMPLE.parent / "demo.py")
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    assert demo.main([]) == 0
    out = capsys.readouterr().out
    assert "ACCEPTED (unexpected)" not in out
    assert "only a person can merge a branch" in out and "Change log verified" in out
    assert "an agent editing the baseline directly: refused" in out
    assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------- review fixes

def test_merge_needs_the_digest_of_what_the_person_reviewed(store):
    b = open_branch(store, "longer endurance", **AGENT)
    propose(store, b, "update", {"id": "REQ-01", "values": {"limit": LIMIT35}}, **AGENT)
    with pytest.raises(RecordRefused, match="reviewed"):
        merge(store, b, reason="ok", **HUMAN)
    with pytest.raises(RecordRefused, match="changed since"):
        merge(store, b, reason="ok", reviewed="0" * 64, **HUMAN)
    assert store.get_item("REQ-01").values["limit"]["value"] == 30


def test_merge_refused_if_the_branch_changed_after_review(store):
    b = open_branch(store, "longer endurance", **AGENT)
    propose(store, b, "update", {"id": "REQ-01", "values": {"limit": LIMIT35}}, **AGENT)
    reviewed = diff(store, b)["digest"]
    propose(store, b, "update", {"id": "PRT-01", "values": {"unit_cost": 1}}, **AGENT)  # slipped in after review
    with pytest.raises(RecordRefused, match="changed since"):
        merge(store, b, reason="ok", reviewed=reviewed, **HUMAN)
    assert store.get_item("PRT-01").values["unit_cost"] == 420
    assert store.get_item("REQ-01").values["limit"]["value"] == 30
    merge(store, b, reason="both reviewed", reviewed=diff(store, b)["digest"], **HUMAN)
    assert store.get_item("PRT-01").values["unit_cost"] == 1
    assert store.get_history(b)[-1].changes["reviewed"] == diff(store, b)["digest"]


def test_branch_tables_are_append_only(store):
    import sqlite3
    b = open_branch(store, "longer endurance", **AGENT)
    propose(store, b, "update", {"id": "REQ-01", "values": {"limit": LIMIT35}}, **AGENT)
    merge(store, b, reason="ok", reviewed=diff(store, b)["digest"], **HUMAN)
    for sql in ("UPDATE branches SET name = 'x'", "DELETE FROM branches",
                "UPDATE branch_ops SET args = '{}'", "DELETE FROM branch_ops",
                "UPDATE branch_events SET event = 'discarded'", "DELETE FROM branch_events",
                "UPDATE baselines SET reason = 'x'", "DELETE FROM baselines"):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            store.con.execute(sql)


def test_branch_status_changes_are_appended_events(store):
    b = open_branch(store, "idea", **AGENT)
    before = dict(store.con.execute("SELECT * FROM branches WHERE id = ?", (b,)).fetchone())
    update_from_base(store, b, **HUMAN)
    discard(store, b, **AGENT)
    after = dict(store.con.execute("SELECT * FROM branches WHERE id = ?", (b,)).fetchone())
    assert before == after
    events = [r["event"] for r in store.con.execute("SELECT event FROM branch_events WHERE branch_id = ? ORDER BY n",
                                                    (b,))]
    assert events == ["rebase", "discarded"]
    assert list_branches(store)[0]["status"] == "discarded"


def test_baseline_records_are_hashed_and_tied_to_the_change_log(store):
    from atoms_os.record.branches import verify_baselines
    b = open_branch(store, "longer endurance", **AGENT)
    propose(store, b, "update", {"id": "REQ-01", "values": {"limit": LIMIT35}}, **AGENT)
    bl = merge(store, b, reason="ok", reviewed=diff(store, b)["digest"], **HUMAN)
    row = store.con.execute("SELECT hash FROM baselines WHERE id = ?", (bl,)).fetchone()
    assert len(row["hash"]) == 64
    assert store.get_history(b)[-1].changes["baseline_sha256"] == row["hash"]
    assert verify_baselines(store) == []
    store.con.execute("DROP TRIGGER baselines_no_update")
    store.con.execute("UPDATE baselines SET reason = 'edited later' WHERE id = ?", (bl,))
    store.con.commit()
    assert any(bl in p for p in verify_baselines(store))


def test_every_end_of_a_removed_link_is_a_cause(store):
    """Why walk() needs no separate seed for removed links: both ends already enter as causes."""
    b = open_branch(store, "retest", **AGENT)
    propose(store, b, "unlink", {"source": "TST-02", "target": "REQ-02", "rel": "verifies"}, **AGENT)
    rep = impact_of_branch(store, b)
    assert {"TST-02", "REQ-02"} <= set(rep["changed"])
    assert rep["causes"]["TST-02"] == ["link", "link:verifies"] and rep["causes"]["REQ-02"] == ["link", "link:verifies"]
    assert {a["id"]: a["path"] for a in rep["affected"]} == EXPECTED_UNLINK_AFFECTED
