"""Command line: python -m atoms_os.experiments <command> [--root R] [--home H]

    scan            list latest records computed on a bad engine version (exit 1 if any)
    check-issues    validate the engine-issue register
    check-records   check the record files (ids, chains, JSON)
    rebuild         rebuild evidence.sqlite from the record files
    gate            refuse staged run data that is not recorded (used by the pre-commit hook)
    install-gate    install the gate as the repository's pre-commit hook
"""
from __future__ import annotations

import argparse
import subprocess
import sys

from . import gate, issues, records, scan
from .project import project


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atoms_os.experiments", description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=("scan", "check-issues", "check-records", "rebuild", "gate", "install-gate"))
    ap.add_argument("--root", help="project root (default: ATOMS_ROOT or the current folder)")
    ap.add_argument("--home", help="evidence folder (default: ATOMS_HOME or <root>/.atoms)")
    a = ap.parse_args(argv)
    proj = project(a.root, a.home)
    if a.command == "scan":
        hits = scan(proj)
        reg = issues.load(proj.issues_file)
        for rid, origin, ids in hits:
            print(rid[:12], origin, issues.label(ids, reg))
        return 1 if hits else 0
    if a.command == "check-issues":
        issues.validate(issues.load(proj.issues_file), proj.issue_id)
        print("issues ok")
        return 0
    if a.command == "check-records":
        problems = records.check(proj.records)
        print("\n".join(problems) or f"{len(records.load_all(proj.records))} record files ok")
        return 1 if problems else 0
    if a.command == "rebuild":
        print(f"{records.rebuild(proj.db, proj.records)} records -> {proj.db}")
        return 0
    if a.command == "gate":
        bad = gate.check(proj.root, proj.db, proj.home)
        if bad:
            print(gate.report(bad), file=sys.stderr)
            return 1
        return 0
    try:
        ok, msg = gate.install(proj.root)
    except subprocess.CalledProcessError:
        ok, msg = False, f"not a git repository: {proj.root}"
    print(msg, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
