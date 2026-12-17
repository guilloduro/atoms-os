"""Tests for atoms_os.ledger: append-only, hash chain, idempotent source keys, tamper detection, CLI."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from atoms_os import ledger


@pytest.fixture
def db(tmp_path):
    return tmp_path / "ledger.sqlite"


def test_emit_returns_increasing_seq_and_chain_verifies(db):
    a = ledger.emit("solver", "run", "bracket-v1", "static load case 1", verdict="PASS", metrics={"max_stress_mpa": 120.5}, db=db)
    b = ledger.emit("reviewer", "check", "bracket-v1", "margin above 0.2", verdict="PASS", db=db)
    assert (a, b) == (1, 2)
    assert ledger.verify(db) == (True, 2)
    evs = ledger.events(db=db)
    assert [e["summary"] for e in evs] == ["static load case 1", "margin above 0.2"]
    assert evs[0]["metrics"] == {"max_stress_mpa": 120.5}
    assert evs[0]["prev_hash"] == "genesis" and evs[1]["prev_hash"] == evs[0]["hash"]


def test_source_key_is_idempotent(db):
    assert ledger.emit("importer", "run", "x", "first", source_key="run:1", db=db) == 1
    assert ledger.emit("importer", "run", "x", "again", source_key="run:1", db=db) is None
    assert len(ledger.events(db=db)) == 1


def test_update_and_delete_are_refused(db):
    ledger.emit("a", "b", "c", "d", db=db)
    con = sqlite3.connect(db)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("UPDATE events SET summary='changed'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("DELETE FROM events")
    con.close()
    assert ledger.verify(db) == (True, 1)


def test_tampering_is_detected_at_the_first_changed_event(db, tmp_path):
    for i in range(4):
        ledger.emit("tool", "run", "part", f"run {i}", db=db)
    copy = tmp_path / "copy.sqlite"
    shutil.copy(db, copy)
    con = sqlite3.connect(copy)
    con.execute("DROP TRIGGER ledger_no_update")  # someone with file access edits history
    con.execute("UPDATE events SET summary='run 2 (edited)' WHERE seq=3")
    con.commit()
    con.close()
    assert ledger.verify(copy) == (False, 2)
    assert ledger.verify(db) == (True, 4)


def test_jsonl_mirror_matches_the_database(db):
    ledger.emit("tool", "run", "part", "one", db=db)
    ledger.emit("tool", "run", "part", "two", db=db, mirror=False)
    lines = [json.loads(l) for l in db.with_suffix(".jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 1 and lines[0]["hash"] == ledger.events(db=db)[0]["hash"]


def test_artifacts_are_digested_relative_to_root(db, tmp_path):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "result.csv").write_bytes(b"a,b\n1,2\n")
    ledger.emit("tool", "run", "part", "with file", artifacts=["out/result.csv", "out/missing.csv"], root=tmp_path, db=db)
    arts = ledger.events(db=db)[0]["artifacts"]
    assert arts[0]["path"] == "out/result.csv" and len(arts[0]["sha256"]) == 16 and arts[0]["bytes"] == 8
    assert arts[1] == {"path": "out/missing.csv", "sha256": None, "bytes": None}


def test_default_location_from_env_and_cwd(tmp_path, monkeypatch):
    monkeypatch.delenv("ATOMS_LEDGER_DB", raising=False)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    assert ledger.default_db() == tmp_path / ".atoms" / "ledger.sqlite"
    ledger.emit("a", "b", "c", "d")
    assert (tmp_path / ".atoms" / "ledger.sqlite").exists()
    monkeypatch.setenv("ATOMS_LEDGER_DB", str(tmp_path / "elsewhere.sqlite"))
    assert ledger.default_db() == tmp_path / "elsewhere.sqlite"


def test_reading_a_missing_ledger_does_not_create_it(db):
    assert ledger.events(db=db) == [] and ledger.verify(db) == (True, 0)
    assert not db.exists()


def test_concurrent_writers_keep_one_chain(db):
    ledger.emit("init", "x", "y", "z", db=db)
    errors = []

    def write(k):
        try:
            for i in range(10):
                ledger.emit(f"w{k}", "run", "part", f"{k}-{i}", db=db, mirror=False)
        except Exception as e:  # pragma: no cover - reported below
            errors.append(e)

    threads = [threading.Thread(target=write, args=(k,)) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert ledger.verify(db) == (True, 41)


def cli(*args):
    src = str(Path(ledger.__file__).resolve().parents[1])
    env = {**os.environ, "PYTHONPATH": src + os.pathsep + os.environ.get("PYTHONPATH", "")}
    return subprocess.run([sys.executable, "-m", "atoms_os.ledger", *args], capture_output=True, text=True, env=env)


def test_cli_verify_and_tail(db, tmp_path):
    ledger.emit("tool", "run", "part", "hello ledger", verdict="PASS", db=db)
    v = cli("verify", "--db", str(db))
    assert v.returncode == 0 and "hash chain OK (1 valid events)" in v.stdout
    t = cli("tail", "5", "--db", str(db))
    assert t.returncode == 0 and "hello ledger" in t.stdout
    con = sqlite3.connect(db)
    con.execute("DROP TRIGGER ledger_no_update")
    con.execute("UPDATE events SET verdict='FAIL'")
    con.commit()
    con.close()
    broken = cli("verify", "--db", str(db))
    assert broken.returncode == 1 and "BROKEN at event 1" in broken.stdout


# --- regression tests for the review findings (hash encoding, read-only verify, truncation, paths, time, order) ---

def _tamper(db, sql, *triggers):
    con = sqlite3.connect(db)
    for t in triggers or ("ledger_no_update",):
        con.execute(f"DROP TRIGGER IF EXISTS {t}")
    con.execute(sql)
    con.commit()
    con.close()


def test_hash_uses_a_versioned_canonical_json_encoding():
    assert ledger.HASH_VERSION == 2
    base = ["2026-01-01T00:00:00+00:00", "a", "b"]
    # text moved across a field boundary, and None versus "", must give different hashes
    assert ledger._hash("p", base + ["s|x", "y"]) != ledger._hash("p", base + ["s", "x|y"])
    assert ledger._hash("p", base + [None]) != ledger._hash("p", base + [""])


def test_moving_text_between_fields_is_detected(db, tmp_path):
    ledger.emit("tool", "run", "s", "x|y", db=db)
    copy = tmp_path / "moved.sqlite"
    shutil.copy(db, copy)
    _tamper(copy, "UPDATE events SET subject='s|x', summary='y' WHERE seq=1")
    assert ledger.verify(copy)[0] is False


def test_null_changed_to_empty_text_is_detected(db, tmp_path):
    ledger.emit("tool", "run", "part", "no verdict", db=db)
    copy = tmp_path / "null.sqlite"
    shutil.copy(db, copy)
    _tamper(copy, "UPDATE events SET verdict='' WHERE seq=1")
    assert ledger.verify(copy)[0] is False


def test_verify_is_read_only_and_reports_removed_triggers(db):
    for i in range(2):
        ledger.emit("tool", "run", "part", f"run {i}", db=db, mirror=False)
    con = sqlite3.connect(db)
    con.execute("DROP TRIGGER ledger_no_delete")
    con.commit()
    con.close()
    before = db.read_bytes()
    ok, n = ledger.verify(db)
    assert db.read_bytes() == before, "verify must not write to the ledger"
    con = sqlite3.connect(db)
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    con.close()
    assert "ledger_no_delete" not in names, "verify must not recreate a removed trigger"
    assert (ok, n) == (False, 2)
    report = ledger.audit(db)
    assert any("ledger_no_delete" in f for f in report["findings"])


def test_tail_truncation_is_detected_against_an_anchor(db, tmp_path):
    for i in range(4):
        ledger.emit("tool", "run", "part", f"run {i}", db=db, mirror=False)
    a = ledger.anchor(db)
    assert a["count"] == 4 and a["head"] == ledger.events(db=db)[-1]["hash"] and a["hash_version"] == 2
    copy = tmp_path / "truncated.sqlite"
    shutil.copy(db, copy)
    _tamper(copy, "DELETE FROM events WHERE seq=4", "ledger_no_delete")
    con = sqlite3.connect(copy)  # put the guard back, so only the truncation is left to find
    con.executescript("CREATE TRIGGER ledger_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT, 'x'); END;")
    con.close()
    assert ledger.verify(copy) == (True, 3), "without an anchor a cut tail cannot be seen"
    assert ledger.verify(copy, expected_head=a["head"], expected_count=a["count"]) == (False, 3)
    report = ledger.audit(copy, expected_head=a["head"], expected_count=a["count"])
    assert any("truncat" in f for f in report["findings"])
    # the intact ledger still matches its anchor, also after more events are appended
    assert ledger.verify(db, expected_head=a["head"], expected_count=a["count"]) == (True, 4)
    ledger.emit("tool", "run", "part", "later", db=db, mirror=False)
    assert ledger.verify(db, expected_head=a["head"], expected_count=a["count"]) == (True, 5)
    assert ledger.verify(db, expected_head="0" * 64) == (False, 5)


def test_anchor_file_and_cli(db, tmp_path):
    for i in range(3):
        ledger.emit("tool", "run", "part", f"run {i}", db=db, mirror=False)
    anchors = tmp_path / "anchors.jsonl"
    out = cli("anchor", "--db", str(db), "--out", str(anchors))
    assert out.returncode == 0, out.stderr
    saved = json.loads(anchors.read_text(encoding="utf-8").splitlines()[-1])
    assert saved["count"] == 3 and json.loads(out.stdout)["head"] == saved["head"]
    assert str(tmp_path) not in anchors.read_text(encoding="utf-8"), "an anchor holds no local path"
    assert cli("verify", "--db", str(db), "--anchor", str(anchors)).returncode == 0
    copy = tmp_path / "cut.sqlite"
    shutil.copy(db, copy)
    _tamper(copy, "DELETE FROM events WHERE seq=3", "ledger_no_delete")
    bad = cli("verify", "--db", str(copy), "--anchor", str(anchors))
    assert bad.returncode == 1 and "truncat" in bad.stdout


def test_events_are_ordered_by_sequence_not_by_time_text(db):
    ledger.emit("a", "run", "x", "first written", time="2030-01-01T00:00:00+00:00", db=db)
    ledger.emit("a", "run", "x", "second written", time="2020-01-01T00:00:00+00:00", db=db)
    assert [e["seq"] for e in ledger.events(db=db)] == [1, 2]


def test_times_written_by_the_ledger_are_utc(db):
    ledger.emit("a", "b", "c", "d", db=db)
    e = ledger.events(db=db)[0]
    for k in ("time", "recorded"):
        assert e[k].endswith(("+00:00", "Z")), e[k]


def test_default_location_prefers_the_project_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("ATOMS_LEDGER_DB", raising=False)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path / "proj"))
    assert ledger.default_db() == tmp_path / "proj" / ".atoms" / "ledger.sqlite"
    monkeypatch.setenv("ATOMS_LEDGER_DB", str(tmp_path / "x.sqlite"))
    assert ledger.default_db() == tmp_path / "x.sqlite"


def test_file_digest_never_stores_absolute_paths(tmp_path, monkeypatch):
    root = tmp_path / "root"
    (root / "out").mkdir(parents=True)
    (root / "out" / "r.csv").write_bytes(b"1")
    outside = tmp_path / "elsewhere" / "secret-dir" / "data.bin"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"22")
    assert ledger.file_digest(root / "out" / "r.csv", root=root)["path"] == "out/r.csv"
    d = ledger.file_digest(outside, root=root)
    assert d["path"] == "data.bin" and d["bytes"] == 2
    monkeypatch.chdir(root)
    assert ledger.file_digest(outside)["path"] == "data.bin", "without a root, paths are relative to the cwd"
    assert ledger.file_digest(root / "out" / "r.csv")["path"] == "out/r.csv"
