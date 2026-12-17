"""Shared helpers for the atoms_os.experiments tests: a throwaway git project with a tiny synthetic engine."""
from __future__ import annotations

import importlib
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from atoms_os.experiments import project

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def git(root, *args) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                           *args], capture_output=True, text=True, check=True).stdout.strip()


def make_project(tmp_path: Path, **options):
    """A git repo with engine package toy_<random>/model.py (synthetic: y = 2 x), a run file, and one commit.
    Returns (Project, package name, imported model module). Call drop(pkg, root) afterwards."""
    root = tmp_path / "proj"
    pkg = "toy_" + uuid.uuid4().hex[:8]
    (root / pkg).mkdir(parents=True)
    (root / "runs").mkdir()
    (root / pkg / "__init__.py").write_text("", encoding="utf-8")
    (root / pkg / "model.py").write_text("def double(x):\n    return 2 * x\n", encoding="utf-8", newline="\n")
    (root / "runs" / "r1.json").write_text('{"o.y": 2}\n', encoding="utf-8")
    (root / ".gitignore").write_text(".atoms/\n", encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", pkg, ".gitignore")
    git(root, "commit", "-q", "-m", "engine")
    sys.path.insert(0, str(root))
    model = importlib.import_module(f"{pkg}.model")
    options.setdefault("engine", (pkg,))
    return project(root=root, **options), pkg, model


def drop(pkg: str, root: Path):
    for name in [m for m in sys.modules if m == pkg or m.startswith(pkg + ".")]:
        del sys.modules[name]
    if str(root) in sys.path:
        sys.path.remove(str(root))


def plan_card(pkg, **over):
    c = {"slug": "toy-double", "title": "Doubling check", "question": "Does the model double its input?",
         "why": "example", "asked_by": "example: reviewer", "hypothesis": "y equals 2 x",
         "hypotheses": [{"id": "H1", "text": "y = 2 at x = 1", "decided_by": "o.y of run r1 equals 2", "verdict": "open"}],
         "kind": "simulation", "method": "call the model once", "using": [f"{pkg}/model.py"]}
    c.update(over)
    return c


def done_card(pkg, **over):
    c = {**plan_card(pkg), "setup": {"x": 1}, "runs": [{"name": "r1", "file": "runs/r1.json", "trials": 1}],
         "results": [{"name": "y", "value": 2.0, "unit": "1", "conditions": "x = 1", "run": "r1"}],
         "hypotheses": [{"id": "H1", "text": "y = 2 at x = 1", "decided_by": "o.y of run r1 equals 2",
                         "verdict": "held"}],
         "answer": "y = 2", "next": "none", "conclusion": "it doubles", "limitations": "one point",
         "checks": "by hand", "status": "draft"}
    c.update(over)
    return c


def run_now(proj, name="r1", content='{"o.y": 2}\n'):
    """Write a run file now (after the plan), as a real run would."""
    f = proj.root / "runs" / f"{name}.json"
    f.write_text(content, encoding="utf-8")
    return f


def age(path, seconds):
    """Set a file's modification time to `seconds` ago."""
    import os
    import time
    t = time.time() - seconds
    os.utime(path, (t, t))
