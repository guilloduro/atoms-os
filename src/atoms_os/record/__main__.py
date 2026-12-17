"""Command line for the record.

    python -m atoms_os.record check BUNDLE.json [--ontology ONTOLOGY.json]
    python -m atoms_os.record load BUNDLE.json --actor NAME --actor-type human|agent --reason TEXT [--db PATH]
    python -m atoms_os.record verify [--db PATH]
    python -m atoms_os.record hunt [--db PATH] [--today YYYY-MM-DD]

``check`` reads nothing but its arguments and exits 1 if the bundle does not fit, so it can run in CI.
The database is ``--db``, else the environment variable ``ATOMS_RECORD_DB``, else ``.atoms/record.sqlite`` under
the current directory. ``load`` installs the ontology first if the store has none. ``load`` writes the baseline,
so it is refused for ``--actor-type agent`` (exit 1); agents propose changes on a branch (``branches.py``).
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
from pathlib import Path

from .ontology import Ontology, RecordRefused, validate
from .program import program_ontology
from .queries import format_findings, hunt
from .store import ItemStore


def default_db() -> Path:
    return Path(os.environ.get("ATOMS_RECORD_DB") or Path.cwd() / ".atoms" / "record.sqlite")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atoms_os.record")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("bundle")
    c.add_argument("--ontology")
    ld = sub.add_parser("load")
    ld.add_argument("bundle")
    ld.add_argument("--ontology")
    ld.add_argument("--actor", required=True)
    ld.add_argument("--actor-type", required=True, choices=["human", "agent"])
    ld.add_argument("--reason", required=True)
    for p in (ld, sub.add_parser("verify"), h := sub.add_parser("hunt")):
        p.add_argument("--db", default=None)
    h.add_argument("--today", default=None)
    a = ap.parse_args(argv)

    if a.cmd == "check":
        onto = Ontology.load(a.ontology) if a.ontology else program_ontology()
        bundle = json.loads(Path(a.bundle).read_text(encoding="utf-8"))
        errors = validate(onto, bundle.get("items", []), bundle.get("links", []))
        for e in errors:
            print(e)
        print(f"{len(errors)} error(s)" if errors else "fits the ontology")
        return 1 if errors else 0

    with ItemStore(a.db or default_db()) as store:
        if a.cmd == "load":
            try:
                if store._ontology is None:
                    onto = Ontology.load(a.ontology) if a.ontology else program_ontology()
                    store.set_ontology(onto, a.actor, a.actor_type, a.reason)
                n = store.load_bundle(json.loads(Path(a.bundle).read_text(encoding="utf-8")),
                                      a.actor, a.actor_type, a.reason)
            except RecordRefused as e:
                print("\n".join(e.errors))
                return 1
            print(f"loaded {n['items']} items and {n['links']} links")
            return 0
        if a.cmd == "verify":
            ok, n, msg = store.verify_log()
            print(msg)
            return 0 if ok else 1
        if store._ontology is None:
            print("the store is empty: run 'python -m atoms_os.record load <bundle.json>' first", file=sys.stderr)
            return 1
        today = datetime.date.fromisoformat(a.today) if a.today else datetime.date.today()
        print(format_findings(hunt(store, today)))
        return 0


if __name__ == "__main__":
    sys.exit(main())
