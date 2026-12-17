"""Commit gate: staged run data whose content is not in the evidence store is refused."""
import shutil
import subprocess
from pathlib import Path

import pytest

from atoms_os.experiments import Archive, gate
from atoms_os.experiments.__main__ import main

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)


def _repo(tmp_path, recorded: bytes):
    repo = tmp_path / "repo"
    (repo / "results").mkdir(parents=True)
    _git(repo, "init", "-q")
    raw = tmp_path / "recorded.json"
    raw.write_bytes(recorded)
    db = repo / ".atoms" / "evidence.sqlite"
    with Archive(db) as arc:
        arc.add("simulation", "run a", {}, origin="results/run_a.json", artifacts=[("run", raw)])
    return repo, db


def test_gate_blocks_an_unrecorded_run_and_passes_a_recorded_one(tmp_path):
    repo, db = _repo(tmp_path, b'{"T": 1}')
    (repo / "results" / "run_a.json").write_bytes(b'{"T": 1}')
    _git(repo, "add", "results/run_a.json")
    assert gate.check(repo, db) == []
    (repo / "results" / "run_b.json").write_bytes(b'{"T": 2}')
    _git(repo, "add", "results/run_b.json")
    assert [Path(p).name for p in gate.check(repo, db)] == ["run_b.json"]


def test_gate_ignores_code_notes_and_the_evidence_store_itself(tmp_path):
    repo, db = _repo(tmp_path, b"x")
    (repo / "model.py").write_text("x = 1\n")
    (repo / "NOTES.md").write_text("notes\n")
    _git(repo, "add", "model.py", "NOTES.md")
    _git(repo, "add", "-f", ".atoms/records")
    assert gate.check(repo, db) == []


def test_three_data_files_in_one_folder_count_as_run_data(tmp_path):
    repo, db = _repo(tmp_path, b"x")
    (repo / "study").mkdir()
    for i in range(3):
        (repo / "study" / f"t{i}.csv").write_text(f"{i}\n")
    _git(repo, "add", "study")
    assert len(gate.check(repo, db)) == 3


def test_a_manifest_entry_counts_as_recorded(tmp_path):
    repo, db = _repo(tmp_path, b"x")
    big = repo / "results" / "big.csv"
    big.write_text("1,2,3\n")
    manifest = tmp_path / "manifest.json"
    import json
    manifest.write_text(json.dumps([{"path": "results/big.csv", "sha256": gate.sha256(big)}]))
    with Archive(db) as arc:
        arc.add("study", "backfill", {}, origin="experiment/bf", artifacts=[("manifest", manifest)])
    _git(repo, "add", "results/big.csv")
    assert gate.check(repo, db) == []


def test_install_writes_the_hook_once_and_the_cli_reports(tmp_path, capsys):
    repo, db = _repo(tmp_path, b"x")
    ok, msg = gate.install(repo)
    hook = repo / ".git" / "hooks" / "pre-commit"
    body = hook.read_text(encoding="utf-8")
    assert ok and str(hook.name) in msg
    assert gate.MARK in body and "-m atoms_os.experiments gate" in body
    assert gate.install(repo)[0]
    assert hook.read_text(encoding="utf-8") == body
    (repo / "results" / "run_c.json").write_text("{}")
    _git(repo, "add", "results/run_c.json")
    assert main(["gate", "--root", str(repo)]) == 1
    assert "run_c.json" in capsys.readouterr().err


# ---------------------------------------------------------------- review finding 3: hash what will be committed
def test_the_gate_hashes_the_staged_blob_not_the_working_tree(tmp_path):
    repo, db = _repo(tmp_path, b'{"T": 1}')
    run = repo / "results" / "run_b.json"
    run.write_bytes(b'{"T": 999}')                       # never recorded
    _git(repo, "add", "results/run_b.json")
    assert [Path(p).name for p in gate.check(repo, db)] == ["run_b.json"]
    run.write_bytes(b'{"T": 1}')                         # working tree now holds recorded bytes; the index does not
    assert [Path(p).name for p in gate.check(repo, db)] == ["run_b.json"]


def test_a_staged_file_deleted_from_the_working_tree_is_still_checked(tmp_path):
    repo, db = _repo(tmp_path, b'{"T": 1}')
    run = repo / "results" / "run_b.json"
    run.write_bytes(b'{"T": 999}')
    _git(repo, "add", "results/run_b.json")
    run.unlink()
    assert [Path(p).name for p in gate.check(repo, db)] == ["run_b.json"]


def test_recorded_bytes_pass_when_git_converts_line_endings_on_staging(tmp_path):
    repo, db = _repo(tmp_path, b'{"T": 1}\r\n')         # recorded as written on disk, with CRLF
    _git(repo, "config", "core.autocrlf", "true")
    (repo / "results" / "run_a.json").write_bytes(b'{"T": 1}\r\n')
    _git(repo, "add", "results/run_a.json")             # the staged blob has LF
    assert gate.check(repo, db) == []


def test_a_manifest_entry_without_a_hash_does_not_count(tmp_path):
    import json
    repo, db = _repo(tmp_path, b"x")
    big = repo / "results" / "big.csv"
    big.write_bytes(b"1,2,3\n")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps([{"path": "results/big.csv", "bytes": 6}]))      # name and size only
    with Archive(db) as arc:
        arc.add("study", "backfill", {}, origin="experiment/bf", artifacts=[("manifest", manifest)])
    _git(repo, "add", "results/big.csv")
    assert [Path(p).name for p in gate.check(repo, db)] == ["big.csv"]


def test_the_three_file_rule_counts_files_in_the_index(tmp_path):
    repo, db = _repo(tmp_path, b"x")
    (repo / "study").mkdir()
    for i in range(3):
        (repo / "study" / f"t{i}.csv").write_text(f"{i}\n")
    _git(repo, "add", "study")
    (repo / "study" / "t1.csv").unlink()
    (repo / "study" / "t2.csv").unlink()
    assert len(gate.check(repo, db)) == 3


# ---------------------------------------------------------------- review finding 11: never chain onto a foreign hook
def test_install_refuses_a_foreign_pre_commit_hook(tmp_path):
    repo, _ = _repo(tmp_path, b"x")
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    ok, msg = gate.install(repo)
    assert not ok and "another pre-commit hook exists" in msg
    assert hook.read_text(encoding="utf-8") == "#!/bin/sh\nexit 0\n"
    assert main(["install-gate", "--root", str(repo)]) == 1


def test_install_refuses_when_core_hooks_path_is_set(tmp_path):
    repo, _ = _repo(tmp_path, b"x")
    _git(repo, "config", "core.hooksPath", "githooks")
    ok, msg = gate.install(repo)
    assert not ok and "core.hooksPath" in msg
    assert not (repo / ".git" / "hooks" / "pre-commit").exists() and not (repo / "githooks").exists()


# --- regression: a rename must not carry unrecorded run data past the gate ---

def test_a_renamed_and_edited_run_file_is_still_checked(tmp_path):
    from atoms_os.experiments import plan, record
    from experiments_helpers import done_card, drop, git, make_project, plan_card, run_now
    if shutil.which("git") is None:
        pytest.skip("git not on PATH")
    big = "".join(f'{{"o.y{i}": {i}}}\n' for i in range(60))
    proj, pkg, _ = make_project(tmp_path)
    try:
        plan(plan_card(pkg), proj)
        run_now(proj, "r1", big)
        record(done_card(pkg), project=proj)
        git(proj.root, "add", "runs/r1.json")
        assert gate.check(proj.root, proj.db, proj.home) == []
        git(proj.root, "commit", "-q", "-m", "r1")
        git(proj.root, "mv", "runs/r1.json", "runs/r2.json")
        (proj.root / "runs" / "r2.json").write_text(big.replace('"o.y5": 5', '"o.y5": 999'), encoding="utf-8")
        git(proj.root, "add", "runs/r2.json")
        bad = gate.check(proj.root, proj.db, proj.home)
        assert any(Path(str(b)).name == "r2.json" or "r2.json" in str(b) for b in bad), bad
    finally:
        drop(pkg, proj.root)


def test_install_gate_outside_a_repository_says_so(tmp_path, capsys):
    assert main(["install-gate", "--root", str(tmp_path)]) == 1
    assert "not a git repository" in capsys.readouterr().err
