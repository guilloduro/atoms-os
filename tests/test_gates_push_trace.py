"""Tests for atoms_os.gates.push_trace (ported from the original acceptance tests).

Real git in throwaway repositories: a bare remote and a clone under tmp_path, the hook installed the way a user
installs it, and a temporary ledger.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from atoms_os import ledger
from atoms_os.gates import push_trace

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def git(cwd, *args, check=True):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=check).stdout.strip()


@pytest.fixture
def env(tmp_path, monkeypatch):
    db = tmp_path / "ledger.sqlite"
    monkeypatch.setenv("ATOMS_LEDGER_DB", str(db))
    monkeypatch.delenv("CLAUDECODE", raising=False)
    for k in [k for k in os.environ if k.startswith("CODEX_")]:
        monkeypatch.delenv(k)
    remote = tmp_path / "Widget.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(remote))
    repo = tmp_path / "work"
    git(tmp_path, "clone", str(remote), str(repo))
    for k, v in (("user.name", "Test"), ("user.email", "test@example.invalid"), ("commit.gpgsign", "false")):
        git(repo, "config", k, v)
    return type("Env", (), {"tmp": tmp_path, "db": db, "remote": remote, "repo": repo})


def commit(repo, name, text, msg):
    (repo / name).write_bytes(text.encode("utf-8"))
    git(repo, "add", name)
    git(repo, "commit", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


def cli(*args):
    return subprocess.run([sys.executable, str(Path(push_trace.__file__)), *map(str, args)], capture_output=True, text=True)


def pushes(db):
    con = sqlite3.connect(db)
    rows = con.execute("SELECT seq, actor, subject, summary, metrics, detail, source_key FROM events "
                       "WHERE action='push' ORDER BY seq").fetchall()
    con.close()
    return [dict(seq=r[0], actor=r[1], subject=r[2], summary=r[3], metrics=json.loads(r[4]), detail=json.loads(r[5]),
                 key=r[6]) for r in rows]


def hooks_dir(repo):
    return Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "hooks"


def test_every_push_is_one_ordered_event_with_commits_and_files(env):
    out = cli("install", env.repo)
    assert out.returncode == 0, out.stderr
    assert (hooks_dir(env.repo) / "pre-push").exists()
    a = commit(env.repo, "a.txt", "one\ntwo\n", "First: add a")
    b = commit(env.repo, "b.txt", "three\n", "Second: add b")
    git(env.repo, "push", "origin", "main")
    c = commit(env.repo, "a.txt", "one\n", "Third: shorten a")
    git(env.repo, "push", "origin", "main")
    p = pushes(env.db)
    assert len(p) == 2, "one event per push"
    first, second = p
    assert first["subject"] == "Widget main"
    assert [x["sha"] for x in first["detail"]["commits"]] == [b, a], "new branch: every commit not yet on the remote"
    assert first["detail"]["new"] == b and first["detail"]["old"] == "0" * 40
    assert sorted(f["path"] for f in first["detail"]["files"]) == ["a.txt", "b.txt"]
    assert first["metrics"] == {"commits": 2, "files": 2, "added": 3, "deleted": 0}
    assert [x["sha"] for x in second["detail"]["commits"]] == [c]
    assert second["detail"]["old"] == b
    assert second["detail"]["files"] == [{"path": "a.txt", "added": 0, "deleted": 1}]
    assert second["summary"] == "1 commit: Third: shorten a"
    assert second["detail"]["remote"] == "origin" and second["detail"]["branch"] == "main"
    assert second["detail"]["repo_dir"] == "work" and "path" not in second["detail"]
    assert "test@example.invalid" not in json.dumps(p), "no e-mail addresses in the trace"
    assert second["actor"] == "person or other tool"
    assert ledger.verify(env.db) == (True, 2)


def test_a_tracing_failure_never_blocks_a_push(env, monkeypatch):
    cli("install", env.repo)
    blocker = env.tmp / "a-file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("ATOMS_LEDGER_DB", str(blocker / "ledger.sqlite"))  # cannot be created: parent is a file
    commit(env.repo, "a.txt", "x\n", "Push while the ledger cannot be written")
    r = subprocess.run(["git", "push", "origin", "main"], cwd=env.repo, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "push trace: not recorded" in r.stderr
    assert git(env.remote, "rev-parse", "main") == git(env.repo, "rev-parse", "HEAD")


def test_install_with_db_bakes_the_ledger_path_into_the_hook(env, monkeypatch):
    other = env.tmp / "shared" / "ledger.sqlite"
    assert cli("install", env.repo, "--db", other).returncode == 0
    monkeypatch.delenv("ATOMS_LEDGER_DB")
    commit(env.repo, "a.txt", "x\n", "One")
    subprocess.run(["git", "push", "origin", "main"], cwd=env.repo, capture_output=True, text=True,
                   env={k: v for k, v in os.environ.items() if k != "ATOMS_LEDGER_DB"}, check=True)
    assert [p["summary"] for p in pushes(other)] == ["1 commit: One"]


def test_install_keeps_a_foreign_hook_and_is_idempotent(env):
    hooks = hooks_dir(env.repo)
    (hooks / "pre-push").write_text("#!/bin/sh\necho someone else's hook\n", encoding="utf-8")
    r = cli("install", env.repo)
    assert r.returncode != 0 and "kept" in r.stdout + r.stderr
    assert "someone else's hook" in (hooks / "pre-push").read_text(encoding="utf-8")
    (hooks / "pre-push").unlink()
    assert cli("install", env.repo).returncode == 0
    first = (hooks / "pre-push").read_text(encoding="utf-8")
    assert cli("install", env.repo).returncode == 0
    assert (hooks / "pre-push").read_text(encoding="utf-8") == first


def test_backfill_reads_past_pushes_from_the_reflog_once(env):
    a = commit(env.repo, "a.txt", "1\n", "Before the hook: one")
    git(env.repo, "push", "origin", "main")
    b = commit(env.repo, "a.txt", "2\n", "Before the hook: two")
    git(env.repo, "push", "origin", "main")
    for _ in range(2):
        r = cli("backfill", env.repo)
        assert r.returncode == 0, r.stderr
    p = pushes(env.db)
    assert [x["detail"]["new"] for x in p] == [a, b], "oldest first, each once"
    assert p[1]["detail"]["old"] == a
    assert [x["sha"] for x in p[1]["detail"]["commits"]] == [b]
    assert p[0]["detail"]["commits"] == [], "first reflog entry: what came before is unknown, nothing invented"
    assert p[0]["detail"]["recorded_by"] == push_trace.BACKFILL_RECORDED_BY
    cli("install", env.repo)
    git(env.repo, "push", "origin", "main")  # nothing new: the hook's record of the same push is not a second event
    assert len(pushes(env.db)) == 2


def test_clean_url_strips_credentials():
    assert push_trace.clean_url("https://user:tok123@example.invalid/org/repo.git") == "https://example.invalid/org/repo.git"
    assert push_trace.repo_name(".", "git@example.invalid:org/Widget.git") == "Widget"


# --- regression tests: no absolute local paths in the trace, UTC times, the default ledger path ---

def test_the_trace_holds_no_absolute_local_paths(env):
    cli("install", env.repo)
    commit(env.repo, "a.txt", "x\n", "One")
    git(env.repo, "push", "origin", "main")
    git(env.repo, "push", "origin", "main:side")
    p = pushes(env.db)
    assert len(p) == 2
    dump = json.dumps(p)
    for local in {str(env.tmp), str(env.tmp.resolve()), env.tmp.resolve().as_posix(), json.dumps(str(env.tmp))[1:-1]}:
        assert local not in dump, "absolute local path stored"
    d = p[0]["detail"]
    assert d["repo_dir"] == "work"
    assert d["url"] == "local:Widget.git", "a remote on the local disk is reduced to its folder name"


def test_clean_url_reduces_local_paths_and_strips_userinfo():
    assert push_trace.clean_url("C:/Users/someone/repos/Widget.git") == "local:Widget.git"
    assert push_trace.clean_url("/home/someone/Widget.git") == "local:Widget.git"
    assert push_trace.clean_url("file:///home/someone/Widget.git") == "local:Widget.git"
    assert push_trace.clean_url("../Widget") == "local:Widget"
    assert push_trace.clean_url("ssh://user:pw@example.invalid/org/repo.git") == "ssh://example.invalid/org/repo.git"
    assert push_trace.clean_url("git@example.invalid:org/Widget.git") == "git@example.invalid:org/Widget.git"
    assert push_trace.repo_name(".", "C:/Users/someone/repos/Widget.git") == "Widget"


def test_push_times_are_utc(env):
    cli("install", env.repo)
    commit(env.repo, "a.txt", "x\n", "One")
    git(env.repo, "push", "origin", "main")
    con = sqlite3.connect(env.db)
    t, recorded, detail = con.execute("SELECT time, recorded, detail FROM events").fetchone()
    con.close()
    for x in [t, recorded] + [c["time"] for c in json.loads(detail)["commits"]]:
        assert x.endswith(("+00:00", "Z")), x


def test_hook_without_db_follows_the_one_ledger_rule(env, monkeypatch):
    """Without --db the hook records into ATOMS_LEDGER_DB, else $CLAUDE_PROJECT_DIR/.atoms, else the repo's .atoms."""
    cli("install", env.repo)
    proj = env.tmp / "proj"
    commit(env.repo, "a.txt", "x\n", "One")
    e = {k: v for k, v in os.environ.items() if k != "ATOMS_LEDGER_DB"}
    e["CLAUDE_PROJECT_DIR"] = str(proj)
    subprocess.run(["git", "push", "origin", "main"], cwd=env.repo, capture_output=True, text=True, env=e, check=True)
    assert [p["summary"] for p in pushes(proj / ".atoms" / "ledger.sqlite")] == ["1 commit: One"]


def test_clean_url_drops_query_strings_and_fragments():
    assert push_trace.clean_url("https://example.invalid/o/r.git?token=abc#x") == "https://example.invalid/o/r.git"
