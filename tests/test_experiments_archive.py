"""Append-only evidence store and its record files."""
import json
import sqlite3
import subprocess
import shutil

import pytest

from atoms_os.experiments import archive, records
from atoms_os.experiments.archive import Archive

TABLES = {"records": "SELECT * FROM records ORDER BY id", "metrics": "SELECT * FROM metrics ORDER BY record_id, name",
          "claims": "SELECT * FROM claims ORDER BY record_id", "fingerprints": "SELECT * FROM fingerprints ORDER BY record_id",
          "record_artifacts": "SELECT * FROM record_artifacts ORDER BY record_id, sha256",
          "artifacts": "SELECT * FROM artifacts ORDER BY sha256"}


def rows(db):
    con = sqlite3.connect(db)
    try:
        return {t: con.execute(q).fetchall() for t, q in TABLES.items()}
    finally:
        con.close()


def two_records(folder):
    raw = folder / "run.json"
    raw.write_text('{"T_max": 71.5}', encoding="utf-8")
    with Archive(folder / "evidence.sqlite") as a:
        r1 = a.add("study", "first", {"x": 1, "nested": {"b": [1.5, None]}}, origin="studies/a", outcome="held",
                   metrics=[("T max", 71.5, "C", "example")],
                   claims=[("plate", "conductivity", 155.3, "W/(m K)", "sourced", "300 K", "example handbook p.1")],
                   artifacts=[("summary", raw)])
        r2 = a.add("study", "first, again", {"x": 2}, origin="studies/a", outcome="held")
    return r1, r2


def test_history_is_immutable_add_is_idempotent_and_raw_files_survive(tmp_path):
    a = Archive(tmp_path / "evidence.sqlite")
    raw = tmp_path / "trace.bin"
    raw.write_bytes(b"first raw trace")
    rid = a.add("simulation", "one", {"t": 10}, origin="same/path", artifacts=[("telemetry", raw)])
    assert a.add("simulation", "one", {"t": 10}, origin="same/path", artifacts=[("telemetry", raw)]) == rid
    raw.write_bytes(b"new trace")
    newer = a.add("simulation", "one", {"t": 11}, origin="same/path", artifacts=[("telemetry", raw)])
    assert newer != rid
    assert a.db.execute("SELECT supersedes FROM records WHERE id=?", (newer,)).fetchone()[0] == rid
    assert a.db.execute("SELECT count(*) FROM latest_records").fetchone()[0] == 1
    paths = [a.file.parent / r[0] for r in a.db.execute("SELECT object_path FROM artifacts")]
    assert {p.read_bytes() for p in paths} == {b"first raw trace", b"new trace"}
    for sql in ("DELETE FROM records", "UPDATE records SET label='x'", "DELETE FROM artifacts"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            a.db.execute(sql)
    assert a.verify() == []
    paths[0].write_bytes(b"corruption")
    assert len(a.verify()) == 1
    a.close()


def test_reverting_inputs_is_a_new_revision(tmp_path):
    with Archive(tmp_path / "evidence.sqlite") as a:
        first = a.add("simulation", "case", {"input": 1}, origin="case")
        second = a.add("simulation", "case", {"input": 2}, origin="case")
        third = a.add("simulation", "case", {"input": 1}, origin="case")
        assert len({first, second, third}) == 3
        assert a.db.execute("SELECT id FROM latest_records").fetchone()[0] == third
        assert a.add("simulation", "case", {"input": 1}, origin="case") == third


def test_bad_metric_rolls_back_unknown_kind_refused_backup_works(tmp_path):
    a = Archive(tmp_path / "evidence.sqlite")
    with pytest.raises(ValueError):
        a.add("simulation", "bad", {}, origin="bad", metrics=[("pressure", float("inf"), "bar", "bad")])
    assert a.db.execute("SELECT count(*) FROM records").fetchone()[0] == 0
    assert not list((tmp_path / "records").glob("*/*.json")), "no file for a rolled-back record"
    with pytest.raises(ValueError, match="unknown record kind"):
        a.add("vibes", "x", {}, origin="o")
    rid = a.add("research", "unknown value", {}, origin="source",
                claims=[("fluid X", "metal Y", None, "", "unknown", "no source cell", "example table")])
    assert json.loads(a.db.execute("SELECT value_json FROM claims").fetchone()[0]) is None
    a.backup(tmp_path / "backup.sqlite")
    with sqlite3.connect(tmp_path / "backup.sqlite") as db:
        assert db.execute("SELECT id FROM records").fetchone()[0] == rid
    a.close()


def test_kinds_are_configurable(tmp_path):
    with Archive(tmp_path / "e.sqlite", kinds=("bench",)) as a:
        a.add("bench", "x", {}, origin="o")
        with pytest.raises(ValueError):
            a.add("study", "x", {}, origin="o2")


def test_every_record_is_a_file_and_the_catalogue_rebuilds_exactly(tmp_path):
    r1, r2 = two_records(tmp_path)
    files = sorted((tmp_path / "records").glob("*/*.json"))
    assert [f.stem for f in files] == sorted([r1, r2])
    doc = json.loads(records.path_of(r2, tmp_path / "records").read_text(encoding="utf-8"))
    assert doc["supersedes"] == r1 and doc["payload"] == {"json": {"x": 2}}
    out = tmp_path / "rebuilt.sqlite"
    assert records.rebuild(out, tmp_path / "records") == 2
    assert rows(out) == rows(tmp_path / "evidence.sqlite")
    assert records.check(tmp_path / "records") == []


def test_two_copies_merge_by_id_and_a_conflict_is_refused(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    two_records(tmp_path / "a")
    with Archive(tmp_path / "b" / "evidence.sqlite") as b:
        b.add("decision", "only in copy b", {"why": "example"}, origin="decisions/b")
    res = records.export([tmp_path / "a" / "evidence.sqlite", tmp_path / "b" / "evidence.sqlite"], tmp_path / "union")
    assert res["records"] == 3 and res["conflicts"] == []
    doc = json.loads(next((tmp_path / "union").glob("*/*.json")).read_text(encoding="utf-8"))
    doc["label"] = "edited by hand"
    with pytest.raises(ValueError, match="different content"):
        records.write(doc, tmp_path / "union")


def test_non_canonical_payload_text_is_kept_byte_for_byte(tmp_path):
    with Archive(tmp_path / "evidence.sqlite") as a:
        rid = a.add("study", "s", {"x": 1}, origin="o")
    doc = json.loads(records.path_of(rid, tmp_path / "records").read_text(encoding="utf-8"))
    doc["payload"] = {"text": '{ "x" : 1 }'}                 # e.g. written by another encoder
    doc["fingerprint"] = records.content_fingerprint(doc)
    doc["id"] = archive.record_id(doc["fingerprint"], doc["supersedes"])
    records.write(doc, tmp_path / "files")
    assert records.check(tmp_path / "files") == []
    records.rebuild(tmp_path / "again.sqlite", tmp_path / "files")
    con = sqlite3.connect(tmp_path / "again.sqlite")
    assert con.execute("SELECT payload FROM records").fetchone()[0] == '{ "x" : 1 }'
    con.close()
    con = sqlite3.connect(tmp_path / "evidence.sqlite")          # the same text edited into the database instead
    con.execute("DROP TRIGGER records_no_update")
    con.execute("UPDATE records SET payload=? WHERE id=?", ('{ "x" : 1 }', rid))
    con.commit()
    con.close()
    records.export([tmp_path / "evidence.sqlite"], tmp_path / "exported")
    assert any("content does not match its fingerprint" in x for x in records.check(tmp_path / "exported"))


def test_a_record_whose_file_cannot_be_written_is_rolled_back(tmp_path, monkeypatch):
    a = Archive(tmp_path / "evidence.sqlite")

    def broken(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(records, "write", broken)
    with pytest.raises(OSError):
        a.add("study", "s", {"x": 1}, origin="o")
    assert a.db.execute("SELECT count(*) FROM records").fetchone()[0] == 0
    a.close()


def test_a_lost_file_is_written_again_and_a_rebuild_keeps_db_only_records(tmp_path):
    with Archive(tmp_path / "evidence.sqlite") as a:
        rid = a.add("study", "s", {"x": 1}, origin="o")
        records.path_of(rid, tmp_path / "records").unlink()
        assert a.add("study", "s", {"x": 1}, origin="o") == rid
        assert records.path_of(rid, tmp_path / "records").is_file()
    records.path_of(rid, tmp_path / "records").unlink()
    assert records.rebuild(tmp_path / "evidence.sqlite", tmp_path / "records") == 1
    assert records.path_of(rid, tmp_path / "records").is_file()


def test_a_new_record_supersedes_what_arrived_as_files_and_never_forks(tmp_path):
    with Archive(tmp_path / "evidence.sqlite") as first:
        r1 = first.add("study", "v1", {"x": 1}, origin="studies/a")
    (tmp_path / "evidence.sqlite").unlink()                      # a second machine has only the files
    with Archive(tmp_path / "evidence.sqlite") as second:
        r2 = second.add("study", "v2", {"x": 2}, origin="studies/a")
        heads = second.db.execute("SELECT id FROM latest_records WHERE origin='studies/a'").fetchall()
        assert [h[0] for h in heads] == [r2]
        assert second.db.execute("SELECT supersedes FROM records WHERE id=?", (r2,)).fetchone()[0] == r1


def test_damaged_files_and_loops_are_reported(tmp_path):
    two_records(tmp_path)
    files = sorted((tmp_path / "records").glob("*/*.json"))
    files[0].write_text('{"id": "trunc', encoding="utf-8")
    problems = records.check(tmp_path / "records")
    assert any("not valid JSON" in p and "git checkout" in p for p in problems)
    d = {"id": "a" * 64, "supersedes": "b" * 64, "imported_at": "1"}
    e = {"id": "b" * 64, "supersedes": "a" * 64, "imported_at": "2"}
    with pytest.raises(ValueError, match="loop"):
        records._ordered([d, e])


def test_an_edited_record_file_is_detected(tmp_path):
    r1, _ = two_records(tmp_path)
    p = records.path_of(r1, tmp_path / "records")
    doc = json.loads(p.read_text(encoding="utf-8"))
    doc["fingerprint"] = "0" * 64
    p.write_text(json.dumps(doc), encoding="utf-8")
    assert any("does not match its fingerprint" in x for x in records.check(tmp_path / "records"))


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_the_catalogue_builds_from_a_commit_without_writing_files(tmp_path):
    repo = tmp_path / "repo"
    home = repo / ".atoms"
    home.mkdir(parents=True)
    two_records(home)

    def run(*a):
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a],
                       check=True, capture_output=True)
    run("init", "-q")
    run("add", ".atoms/records")
    run("commit", "-q", "-m", "records")
    docs = records.from_git(repo, ".atoms/records", "HEAD")
    assert len(docs) == 2
    records.rebuild(tmp_path / "from_git.sqlite", tmp_path / "unused", docs=docs)
    assert rows(tmp_path / "from_git.sqlite") == rows(home / "evidence.sqlite")


# ---------------------------------------------------------------- review finding 1: edited content must be detected
@pytest.mark.parametrize("edit", ["outcome", "metric", "payload", "label", "artifact", "provenance"])
def test_check_recomputes_the_fingerprint_from_the_file_content(tmp_path, edit):
    r1, _ = two_records(tmp_path)
    p = records.path_of(r1, tmp_path / "records")
    doc = json.loads(p.read_text(encoding="utf-8"))
    if edit == "outcome":
        doc["outcome"] = "failed"
    elif edit == "metric":
        doc["metrics"][0]["value"] = 42.0
    elif edit == "payload":
        doc["payload"]["json"]["x"] = 42
    elif edit == "label":
        doc["label"] = "edited"
    elif edit == "artifact":
        doc["artifacts"][0]["role"] = "other"
    else:
        doc["provenance"] = {"json": {"by": "someone else"}}
    p.write_text(json.dumps(doc, indent=1, sort_keys=True), encoding="utf-8")
    problems = records.check(tmp_path / "records")
    assert any(r1[:12] in x and "content does not match its fingerprint" in x for x in problems), problems
    with pytest.raises(ValueError, match="content does not match its fingerprint"):
        records.rebuild(tmp_path / "rebuilt.sqlite", tmp_path / "records")


def test_a_record_file_without_a_fingerprint_is_reported(tmp_path):
    r1, _ = two_records(tmp_path)
    p = records.path_of(r1, tmp_path / "records")
    doc = json.loads(p.read_text(encoding="utf-8"))
    doc["fingerprint"] = None
    p.write_text(json.dumps(doc), encoding="utf-8")
    assert any("has no fingerprint" in x for x in records.check(tmp_path / "records"))


def test_the_fingerprint_does_not_depend_on_the_order_metrics_and_files_are_given(tmp_path):
    a1, a2 = tmp_path / "a1.txt", tmp_path / "a2.txt"
    a1.write_bytes(b"one")
    a2.write_bytes(b"two")
    m = [("b", 2, "1", "-"), ("a", 1.5, "1", "-")]
    with Archive(tmp_path / "x" / "e.sqlite") as x, Archive(tmp_path / "y" / "e.sqlite") as y:
        rx = x.add("study", "s", {}, origin="o", metrics=m, artifacts=[("run", a1), ("run", a2)])
        ry = y.add("study", "s", {}, origin="o", metrics=[(n, float(v), u, c) for n, v, u, c in reversed(m)],
                   artifacts=[("run", a2), ("run", a1)])
    assert rx == ry
    assert records.check(tmp_path / "x" / "records") == []
