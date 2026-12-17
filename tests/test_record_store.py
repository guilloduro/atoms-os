"""The item store: ontology enforced on every write, every write logged with who and why, hash chain verifies."""
from __future__ import annotations

import sqlite3

import pytest

from atoms_os.record import Item, ItemStore, RecordRefused, program_ontology
from atoms_os.record.__main__ import main as cli

from record_helpers import AGENT, EXAMPLE, HUMAN, bundle, drone_store, empty_store, requirement


def test_writes_need_an_ontology_first():
    with ItemStore(":memory:") as store:
        with pytest.raises(RecordRefused, match="no ontology"):
            store.create_item(Item("", "Test", "t", {}), reason="r", **HUMAN)


def test_create_assigns_ids_and_never_reuses_deleted_ones():
    with empty_store() as store:
        a = store.create_item(Item("", "Requirement", "A", requirement()), reason="first", **HUMAN)
        b = store.create_item(Item("", "Requirement", "B", requirement()), reason="second", **HUMAN)
        assert (a.id, b.id) == ("REQ-01", "REQ-02")
        store.delete_item("REQ-02", reason="not needed", **HUMAN)
        c = store.create_item(Item("", "Requirement", "C", requirement()), reason="third", **HUMAN)
        assert c.id == "REQ-03"


def test_every_write_says_who_and_why():
    with empty_store() as store:
        with pytest.raises(RecordRefused, match="reason"):
            store.create_item(Item("", "Requirement", "A", requirement()), reason="  ", **HUMAN)
        with pytest.raises(RecordRefused, match="'human' or 'agent'"):
            store.create_item(Item("", "Requirement", "A", requirement()), actor="x", actor_type="robot", reason="r")
        store.create_item(Item("", "Requirement", "A", requirement()), reason="needed for the test", **HUMAN)
        rec = store.get_history("REQ-01")[0]
        assert (rec.actor, rec.actor_type, rec.action, rec.reason) == ("lead (test)", "human", "create_item",
                                                                      "needed for the test")


def test_a_refused_write_leaves_no_trace():
    with empty_store() as store:
        n = len(store.get_history())
        with pytest.raises(RecordRefused, match="owner"):
            store.create_item(Item("", "Requirement", "Mass", requirement(limit={"op": "<=", "value": 6, "unit": "kg"})),
                              reason="add a limit", **HUMAN)
        assert store.list_items() == [] and len(store.get_history()) == n


def test_update_rechecks_the_whole_item_and_none_clears():
    with drone_store() as store:
        with pytest.raises(RecordRefused, match="owner is missing"):
            store.update_item("REQ-01", {"owner": None}, reason="drop owner", **HUMAN)
        store.update_item("REQ-01", {"limit": None, "owner": None, "owner_kind": None, "reason": None},
                          reason="limit withdrawn for review", **HUMAN)
        assert "limit" not in store.get_item("REQ-01").values
        rec = store.get_history("REQ-01")[-1]
        assert rec.changes["delta"]["limit"]["old"]["value"] == 30 and rec.changes["delta"]["limit"]["new"] is None
        store.update_item("REQ-01", {}, name="Flight time", reason="clearer name", **HUMAN)
        assert store.get_history("REQ-01")[-1].changes["delta"]["_name"] == {"old": "Flight endurance",
                                                                             "new": "Flight time"}


def test_delete_logs_each_link_first():
    with drone_store() as store:
        n_links = len(store.list_links(source_id="TST-01")) + len(store.list_links(target_id="TST-01"))
        store.delete_item("TST-01", reason="test replaced", **HUMAN)
        recs = [r for r in store.get_history() if r.reason == "test replaced"]
        assert [r.action for r in recs] == ["remove_link"] * n_links + ["delete_item"]
        assert store.get_item("TST-01") is None and not store.list_links(source_id="TST-01")


def test_link_rules_duplicates_self_links_and_cycles():
    with drone_store() as store:
        with pytest.raises(RecordRefused, match="already exists"):
            store.add_link("TST-01", "REQ-01", "verifies", reason="again", **HUMAN)
        with pytest.raises(RecordRefused, match="itself"):
            store.add_link("PRT-05", "PRT-05", "part_of", reason="r", **HUMAN)
        with pytest.raises(RecordRefused, match="cycle"):  # PRT-03 is already inside PRT-05
            store.add_link("PRT-05", "PRT-03", "part_of", reason="r", **HUMAN)
        with pytest.raises(RecordRefused, match="not allowed from Test to Part"):
            store.add_link("TST-02", "PRT-01", "verifies", reason="r", **HUMAN)
        with pytest.raises(RecordRefused, match="no part_of link"):
            store.remove_link("PRT-01", "SUB-01", "part_of", reason="r", **HUMAN)


def test_change_log_is_append_only_and_tamper_evident():
    with drone_store() as store:
        ok, count, _ = store.verify_log()
        assert ok and count == len(store.get_history())
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            store.con.execute("UPDATE change_log SET reason = 'edited' WHERE seq = 5")
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            store.con.execute("DELETE FROM change_log WHERE seq = 5")
        # Someone with raw write access removes the trigger and edits a record: the chain shows where.
        store.con.execute("DROP TRIGGER change_log_no_update")
        store.con.execute("UPDATE change_log SET reason = 'edited' WHERE seq = 5")
        store.con.commit()
        ok, seq, msg = store.verify_log()
        assert not ok and seq == 5 and "altered" in msg


def test_incremental_verify_matches_full_verify():
    with drone_store() as store:
        assert store.verify_log(incremental=True)[:2] == store.verify_log()[:2]
        store.update_item("PRT-01", {"unit_cost": 450}, reason="new quote", **HUMAN)
        ok, count, _ = store.verify_log(incremental=True)
        assert ok and count == len(store.get_history())


def test_file_store_persists_data_and_ontology(tmp_path):
    db = tmp_path / "rec" / "record.sqlite"
    drone_store(db).close()
    with ItemStore(db) as store:
        assert store.ontology.sha256() == program_ontology().sha256()
        assert store.get_item("REQ-01").values["limit"]["value"] == 30
        assert store.verify_log()[0]
        assert store.check_all() == []


def test_bundle_load_is_all_or_nothing():
    with empty_store() as store:
        b = bundle()
        b["items"][0]["values"]["goal"] = ""
        b["links"].append({"source": "PRT-01", "rel": "blocked_by", "target": "REQ-04"})
        with pytest.raises(RecordRefused) as e:
            store.load_bundle(b, reason="seed", **HUMAN)
        assert len(e.value.errors) == 3  # missing goal, missing reason, missing basis
        assert store.list_items() == []


def test_batch_rolls_back_as_a_whole():
    with empty_store() as store:
        with pytest.raises(RecordRefused):
            with store.batch():
                store.create_item(Item("", "Requirement", "A", requirement()), reason="r", **HUMAN)
                store.create_item(Item("", "Requirement", "B", {"text": "no status"}), reason="r", **HUMAN)
        assert store.list_items() == []


def test_replacing_the_ontology_is_logged_and_refused_if_data_would_not_fit():
    with drone_store() as store:
        stricter = program_ontology().to_dict()
        stricter["objects"]["Part"]["fields"]["supplier_code"] = {"type": "text", "required": True}
        with pytest.raises(RecordRefused, match="does not fit the new ontology") as e:
            store.set_ontology(stricter, reason="tighten", **HUMAN)
        assert sum("missing supplier_code" in x for x in e.value.errors) == len(store.list_items("Part"))
        assert store.ontology.sha256() == program_ontology().sha256()
        looser = program_ontology().to_dict()
        looser["objects"]["Test"]["fields"]["rig"] = {"type": "text"}
        store.set_ontology(looser, reason="tests may name their rig", **HUMAN)
        rec = store.get_history()[-1]
        assert rec.action == "set_ontology" and rec.changes["previous_sha256"] == program_ontology().sha256()


def test_cli_check_load_verify_hunt(tmp_path, capsys):
    assert cli(["check", str(EXAMPLE)]) == 0
    bad = tmp_path / "bad.json"
    bad.write_text('{"items": [{"id": "X-1", "type": "Spaceship", "name": "x"}], "links": []}', encoding="utf-8")
    assert cli(["check", str(bad)]) == 1
    db = str(tmp_path / "cli.sqlite")
    assert cli(["load", str(EXAMPLE), "--db", db, "--actor", "lead", "--actor-type", "human",
                "--reason", "seed"]) == 0
    assert cli(["verify", "--db", db]) == 0
    assert cli(["hunt", "--db", db, "--today", "2026-12-01"]) == 0
    out = capsys.readouterr().out
    assert "unknown object type 'Spaceship'" in out and "questions_to_close_first (2)" in out


# ---------------------------------------------------------------- review fixes

def test_agent_cannot_write_the_baseline_directly():
    with drone_store() as store:
        n = len(store.get_history())
        attempts = [
            lambda: store.create_item(Item("", "Requirement", "A", requirement()), reason="r", **AGENT),
            lambda: store.update_item("PRT-01", {"unit_cost": 1}, reason="r", **AGENT),
            lambda: store.delete_item("TST-02", reason="r", **AGENT),
            lambda: store.add_link("TST-01", "REQ-02", "verifies", reason="r", **AGENT),
            lambda: store.remove_link("TST-02", "REQ-02", "verifies", reason="r", **AGENT),
            lambda: store.load_bundle({"items": [], "links": []}, reason="r", **AGENT),
            lambda: store.set_ontology(program_ontology(), reason="r", **AGENT),
            lambda: store.log(action="update_item", target_id="PRT-01", changes={}, reason="r", **AGENT),
        ]
        for attempt in attempts:
            with pytest.raises(RecordRefused, match="branch"):
                attempt()
        assert len(store.get_history()) == n
        assert store.get_item("PRT-01").values["unit_cost"] == 420 and store.get_item("TST-02") is not None


def test_cli_load_refuses_an_agent(tmp_path, capsys):
    db = tmp_path / "cli.sqlite"
    assert cli(["load", str(EXAMPLE), "--db", str(db), "--actor", "bot", "--actor-type", "agent",
                "--reason", "seed"]) == 1
    assert "branch" in capsys.readouterr().out
    with ItemStore(db) as store:
        assert store.list_items() == [] and store.get_history() == []


def test_change_log_hash_fields_cannot_shift_into_each_other():
    from atoms_os.record.model import ChangeRecord
    ts = "2026-12-01T00:00:00+00:00"
    a = ChangeRecord.compute_hash("genesis", ts, "lead", "human", "create_item", "REQ-01|{}", {}, "r")
    b = ChangeRecord.compute_hash("genesis", ts, "lead", "human", "create_item", "REQ-01", {}, "{}|r")
    assert a != b


def test_hunt_on_an_empty_store_gives_a_one_line_message(tmp_path, capsys):
    assert cli(["hunt", "--db", str(tmp_path / "empty.sqlite")]) == 1
    assert "run 'python -m atoms_os.record load" in capsys.readouterr().err
