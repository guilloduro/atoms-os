"""The request queue from the command line (for agents and scripts).

    python -m atoms_os.agents [--db F] [--roster DIR] [--rules F] list [status ...]
    python -m atoms_os.agents ... show RQ-0001                         one request with its full log
    python -m atoms_os.agents ... add <member> "<title>" "<text>" [source]
    python -m atoms_os.agents ... act RQ-0001 <action> <member> [key=value ...]
                                                                       approve, claim, submit result=..., comment note=...,
                                                                       reassign priority=5 model=... (values from rules.json)
    python -m atoms_os.agents ... next <member>                        the member's next approved request (claims nothing)
    python -m atoms_os.agents ... roster                               members, standing and roster check
    python -m atoms_os.agents ... verify                               recompute the log's hash chain (full)
    python -m atoms_os.agents ... eval <cases.json>                    score the routing rules on labelled cases

Defaults: --db $ATOMS_AGENTS_DB or .atoms/agents.sqlite; --roster $ATOMS_AGENTS_ROSTER or .atoms/roster;
--rules $ATOMS_AGENTS_RULES or .atoms/rules.json. Every change is checked by the rules in workqueue.py and logged;
a refusal prints the rule that said no and exits 1.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import workqueue as q
from .roster import Refused, check_roster, roster
from .routing import evaluate_routing, load_rules


def _default(env, rel):
    return os.environ.get(env) or str(Path.cwd() / ".atoms" / rel)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atoms_os.agents", description="The atoms-os request queue.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--db", default=None)
    ap.add_argument("--roster", default=None)
    ap.add_argument("--rules", default=None)
    ap.add_argument("command", choices=("list", "show", "add", "act", "next", "roster", "verify", "eval"))
    ap.add_argument("args", nargs="*")
    a = ap.parse_args(argv)
    db = a.db or os.environ.get(q.ENV_DB) or None
    roster_dir = a.roster or _default("ATOMS_AGENTS_ROSTER", "roster")
    rules_file = a.rules or _default("ATOMS_AGENTS_RULES", "rules.json")
    args = a.args
    if a.command == "eval":
        res = evaluate_routing(json.loads(Path(args[0]).read_text(encoding="utf-8"))["cases"], load_rules(rules_file))
        for r in res["rows"]:
            print(f"{'ok  ' if r['got'] == r['expected'] else 'MISS'} {r['id']:<8} expected {r['expected']:<10} got {r['got']}")
        print(f"rules v{res['rules_version']}: {res['correct']} / {res['cases']} correct")
        return 0
    con = q.connect(db)
    try:
        if a.command == "list":
            status = args or list(q.OPEN)
            for r in con.execute(f"SELECT * FROM requests WHERE status IN ({','.join('?' * len(status))}) "
                                 "ORDER BY priority DESC, id", status):
                print(f"{r['id']}  P{r['priority']}  {r['status']:<10} {r['assignee'] or '-':<22} "
                      f"{r['model']}/{r['effort']:<6}  {r['title']}")
        elif a.command == "show":
            print(json.dumps(q.record(con, args[0]), indent=2, ensure_ascii=False))
        elif a.command == "verify":
            ok, n = q.verify_log(con, full=True)
            print(f"hash chain OK ({n} events)" if ok else f"hash chain BROKEN after {n} valid events")
            return 0 if ok else 1
        else:
            members, rule_set = roster(roster_dir), load_rules(rules_file)
            if a.command == "add":
                print(q.add_request(con, args[0], args[1], args[2], args[3] if len(args) > 3 else "cli", members, rule_set))
            elif a.command == "act":
                detail = dict(kv.split("=", 1) for kv in args[3:])
                print(q.act(con, args[0], args[1], args[2], members, rule_set, **detail))
            elif a.command == "next":
                r = q.next_for(con, args[0], rule_set)
                print(json.dumps(r, indent=2, ensure_ascii=False) if r else "nothing approved for " + args[0])
            elif a.command == "roster":
                st = q.standing(con, members, rule_set)
                for name, m in members.items():
                    s = st[name]
                    print(f"{m['id']}  {name:<22} {m['kind']:<6} reports to {m['reports_to']:<12} {m['status']:<10} "
                          f"done {s['done']}  doing {s['doing'] or '-'}")
                deps = {d["id"] for d in rule_set.get("departments", [])} or None
                print("\n".join(check_roster(members, deps, rule_set.get("models"), set(rule_set.get("kinds") or {}) or None))
                      or "roster OK")
    except Refused as e:
        print("REFUSED:", e)
        return 1
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
