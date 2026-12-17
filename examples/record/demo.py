"""Walk through atoms_os.record on a synthetic delivery-drone program.

    python examples/record/demo.py [--db PATH]

By default everything stays in memory and nothing is written to disk. Steps:
1. Load the starter ontology and the program from drone_program.json (checked as a whole first).
2. Show refusals: a numeric limit with no owner or reason, a mass in a unit of the wrong kind, a blocked_by link
   with no reason, a part_of loop, and an agent writing the baseline directly.
3. An agent proposes, on a branch, a longer endurance limit; the impact walk lists what that change reaches.
4. The agent's merge is refused; a person merges with a reason and the digest of the diff they reviewed.
5. A mass change on one part, walked up the assembly.
6. The bottleneck queries, then a check of the change log's hash chain.
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

try:
    import atoms_os  # noqa: F401
except ImportError:  # running from a source checkout without installing
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from atoms_os.record import Item, ItemStore, RecordRefused, program_ontology
from atoms_os.record.branches import diff, merge, open_branch, propose
from atoms_os.record.impact import impact_of, impact_of_branch
from atoms_os.record.queries import format_findings, hunt

HERE = Path(__file__).resolve().parent
TODAY = datetime.date(2026, 12, 1)  # fixed so the slack numbers below are reproducible
HUMAN = dict(actor="systems-lead (example)", actor_type="human")
AGENT = dict(actor="sizing-agent (example)", actor_type="agent")


def show_refusal(title, fn):
    try:
        fn()
        print(f"  {title}: ACCEPTED (unexpected)")
    except RecordRefused as e:
        print(f"  {title}: refused")
        for err in e.errors:
            print(f"    - {err}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=":memory:", help="SQLite file to use (default: in memory, nothing written)")
    a = ap.parse_args(argv)
    bundle = json.loads((HERE / "drone_program.json").read_text(encoding="utf-8"))

    with ItemStore(a.db) as store:
        print("1. Load")
        store.set_ontology(program_ontology(), reason="Starter ontology for the example program", **HUMAN)
        n = store.load_bundle(bundle, reason="Initial load of the synthetic drone program", **HUMAN)
        print(f"  loaded {n['items']} items and {n['links']} links; ontology sha256 {store.ontology.sha256()[:12]}")

        print("\n2. Refusals")
        show_refusal("a payload-mass limit with no owner and no reason", lambda: store.create_item(
            Item("", "Requirement", "Payload mass", {
                "text": "The drone shall carry at least 2 kg.", "status": "agreed", "verification": ["test"],
                "source": "synthetic example", "limit": {"op": ">=", "value": 2, "unit": "kg"}}),
            reason="Adding a payload requirement", **HUMAN))
        show_refusal("a battery mass given in minutes", lambda: store.update_item(
            "PRT-01", {"mass": {"value": 30, "unit": "min"}}, reason="unit mix-up", **HUMAN))
        show_refusal("a blocked_by link with no reason or basis", lambda: store.add_link(
            "PRT-03", "DEC-02", "blocked_by", reason="Arms wait on the folding decision", **HUMAN))
        show_refusal("a part_of link that closes a loop", lambda: store.add_link(
            "PRT-05", "PRT-03", "part_of", reason="loop test", **HUMAN))
        show_refusal("an agent editing the baseline directly", lambda: store.update_item(
            "PRT-01", {"unit_cost": 380}, reason="cheaper quote", **AGENT))

        print("\n3. An agent proposes a longer endurance on a branch")
        br = open_branch(store, "Endurance 30 -> 35 min", **AGENT)
        propose(store, br, "update", {"id": "REQ-01", "values": {"limit": {"op": ">=", "value": 35, "unit": "min"},
                                                                 "reason": "Customer asked for a larger reserve."}},
                **AGENT)
        print(f"  baseline REQ-01 limit is still {store.get_item('REQ-01').values['limit']['value']} min")
        d = diff(store, br)
        for c in d["changed"]:
            print(f"  {c['id']}: limit {c['before']['values']['limit']['value']} -> "
                  f"{c['after']['values']['limit']['value']} min")
        rep = impact_of_branch(store, br)
        print(f"  impact: {len(rep['affected'])} items reached")
        for x in rep["affected"]:
            print(f"    {x['id']:7} {x['type']:12} via {' -> '.join(x['path'])}   ({x['why']})")

        print("\n4. Merge")
        show_refusal("merge by the agent", lambda: merge(store, br, reason="looks fine", reviewed=d["digest"], **AGENT))
        bl = merge(store, br, reason="Reserve increase accepted at the design review", reviewed=d["digest"], **HUMAN)
        print(f"  merged by a person as baseline {bl}; REQ-01 limit now "
              f"{store.get_item('REQ-01').values['limit']['value']} min")

        print("\n5. Impact of a mass change on one carbon arm")
        for x in impact_of(store, "PRT-03", fields=["mass"]):
            print(f"    {x['id']:7} {x['type']:12} via {' -> '.join(x['path'])}   ({x['why']})")

        print(f"\n6. Bottleneck findings (today = {TODAY})")
        print(format_findings(hunt(store, TODAY)))

        ok, count, msg = store.verify_log()
        print(f"\nChange log: {msg}")
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
