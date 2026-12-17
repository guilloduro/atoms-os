"""Engine-issue register: bad file versions by content hash mark every result computed on them as suspect."""
import json

import pytest

from atoms_os.experiments import Archive, issues, plan, record, scan
from experiments_helpers import done_card, drop, git, make_project, needs_git, plan_card

BAD, GOOD = "a" * 64, "b" * 64


def issue(**over):
    i = {"id": "EI-001", "title": "unit error in the example model", "status": "open", "what": "kJ used as J",
         "physics": "energy balance needs consistent units", "effect": "rise 1000 x too large",
         "files": ["engine/model.py"], "found_by": {"experiment": "audit"}, "bad_sha256": {"engine/model.py": [BAD]},
         "scope": {"kinds": ["simulation"], "origin_prefixes": ["results/model"], "before": "2026-01-10T00:00:00Z"}}
    i.update(over)
    return i


def test_validate_refuses_incomplete_or_malformed_issues():
    assert issues.validate([issue()])
    for bad in ({"what": ""}, {"id": "BUG-1"}, {"status": "maybe"}, {"status": "fixed"},
                {"found_by": {"how": "x"}}, {"bad_sha256": {"engine/model.py": ["nothex"]}}):
        with pytest.raises(ValueError):
            issues.validate([issue(**bad)])
    with pytest.raises(ValueError, match="unique"):
        issues.validate([issue(), issue()])
    assert issues.validate([issue(id="BUG-7")], id_pattern=r"^BUG-\d+$")
    assert issues.validate([issue(status="fixed", fixed_in="abc1234", fixed_at="2026-01-11T00:00:00Z")])


@pytest.mark.parametrize("prov, kind, origin, when, expect", [
    ({"file_sha256": {"engine/model.py": BAD}}, "study", "experiment/x", "2026-01-12T00:00:00Z", ["EI-001"]),
    ({"file_sha256": {"engine/model.py": GOOD}}, "study", "experiment/x", "2026-01-12T00:00:00Z", []),
    ({}, "simulation", "results/model/run1.json", "2026-01-09T00:00:00Z", ["EI-001"]),   # no fingerprints, in scope
    ({}, "simulation", "results/model/run1.json", "2026-01-11T00:00:00Z", []),           # no fingerprints, after
    ({}, "study", "results/other.json", "2026-01-09T00:00:00Z", []),                     # out of scope
    ({"file_sha256": {"engine/model.py": BAD}}, "study", "experiment/audit", "2026-01-12T00:00:00Z", []),  # the finder
])
def test_affected(prov, kind, origin, when, expect):
    rec = {"kind": kind, "origin": origin, "imported_at": when, "provenance": json.dumps(prov)}
    assert issues.affected(rec, [issue()]) == expect


def test_label_says_whether_it_is_fixed():
    assert issues.label([], [issue()]) == ""
    assert "not fixed yet" in issues.label(["EI-001"], [issue()])
    fixed = issue(status="fixed", fixed_in="abcdef123456", fixed_at="2026-01-11T00:00:00Z")
    assert "fixed in abcdef1, re-run on the fixed engine" in issues.label(["EI-001"], [fixed])


def test_save_load_and_both_line_endings(tmp_path):
    f = tmp_path / "model.py"
    f.write_bytes(b"A = 1\r\nB = 2\r\n")
    hashes = issues.content_hashes(f)
    assert len(hashes) == 2
    f.write_bytes(b"A = 1\nB = 2\n")
    assert issues.content_hashes(f) == hashes
    reg = tmp_path / "issues.json"
    assert issues.load(reg) == []
    issues.save([issue(bad_sha256={"model.py": hashes})], reg)
    assert issues.load(reg)[0]["bad_sha256"]["model.py"] == hashes
    with pytest.raises(ValueError):
        issues.save([issue(what="")], reg)


def test_scan_reads_attached_files_and_manifests(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps([{"path": "results/big.bin", "sha256": BAD}]), encoding="utf-8")
    clean = tmp_path / "clean.json"
    clean.write_text("{}", encoding="utf-8")
    db = tmp_path / "e.sqlite"
    with Archive(db) as arc:
        caught = arc.add("study", "backfilled", {"t": 1}, origin="experiment/bf", artifacts=[("manifest", manifest)])
        fine = arc.add("study", "clean", {"t": 2}, origin="experiment/clean", artifacts=[("card", clean)])
    found = {rid: ids for rid, _, ids in issues.scan(db, [issue()])}
    assert found.get(caught) == ["EI-001"] and fine not in found
    (tmp_path / "objects" / issues.hashlib.sha256(manifest.read_bytes()).hexdigest()).unlink()
    with pytest.raises(RuntimeError, match="incomplete"):
        issues.scan(db, [issue()])


@needs_git
def test_a_result_on_a_bad_version_is_suspect_until_rerun_on_a_fixed_one(tmp_path):
    """The full loop on a real git project: record on v1, file the issue, scan, fix, re-run, scan clean."""
    proj, pkg, model = make_project(tmp_path)
    try:
        plan(plan_card(pkg), proj)
        rid1, _ = record(done_card(pkg), project=proj)
        assert scan(proj) == []
        bad = issues.content_hashes(proj.root / pkg / "model.py")
        issues.save([issue(files=[f"{pkg}/model.py"], bad_sha256={f"{pkg}/model.py": bad}, scope=None)],
                    proj.issues_file)
        assert scan(proj) == [(rid1, "experiment/toy-double", ["EI-001"])]

        # a new record on the same bad version is suspect from birth, with the banner in its report
        rid_again, folder = record(done_card(pkg, conclusion="again"), project=proj)
        saved = json.loads((folder / "experiment.json").read_text(encoding="utf-8"))
        assert saved["provenance"]["engine_issues"] == ["EI-001"]
        assert "suspect: computed with EI-001" in (folder / "EXPERIMENT.md").read_text(encoding="utf-8")

        (proj.root / pkg / "model.py").write_text("def double(x):\n    return x + x\n", encoding="utf-8",
                                                  newline="\n")
        git(proj.root, "commit", "-q", "-am", "fix")
        reg = issues.load(proj.issues_file)
        reg[0].update(status="fixed", fixed_in=git(proj.root, "rev-parse", "HEAD"), fixed_at="2026-01-11T00:00:00Z")
        issues.save(reg, proj.issues_file)
        assert [ids for _, _, ids in scan(proj)] == [["EI-001"]], "fixed in the code, but the result is not re-run"
        rid2, _ = record(done_card(pkg, conclusion="re-run on the fixed engine"), project=proj)
        assert scan(proj) == []
        with Archive(proj.db) as arc:
            assert arc.db.execute("SELECT supersedes FROM records WHERE id=?", (rid2,)).fetchone()[0] == rid_again
    finally:
        drop(pkg, proj.root)
