"""Agents demo: one request through the queue, the approval gate refusing an agent, the permission rules refusing a
claim, a submit and an accept by the wrong member, the hash chain verified, and a tamper detected.

    python examples/agents/demo.py            # works in a temporary folder, leaves nothing behind
    python examples/agents/demo.py --keep DIR # keeps DIR/agents.sqlite, DIR/ledger.sqlite and the team sheet

The roster (1 person, 3 agents), the rules and the request are synthetic examples. No model is called: the agent
actions below are what an agent harness would send to the queue on the agents' behalf.
"""
import argparse
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

try:
    from atoms_os import agents
except ImportError:  # running from a clone without installing
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    from atoms_os import agents
from atoms_os.agents import staffing, workqueue

HERE = Path(__file__).resolve().parent


def show(con, rid):
    r = con.execute("SELECT status, kind, assignee, model, effort, priority FROM requests WHERE id=?", (rid,)).fetchone()
    print(f"  {rid}: status={r['status']} kind={r['kind']} assignee={r['assignee']} "
          f"model={r['model']}/{r['effort']} priority={r['priority']}")


def try_act(con, rid, action, actor, members, rules, **detail):
    try:
        state = agents.act(con, rid, action, actor, members, rules, **detail)
        print(f"  {actor:<22} {action:<8} -> {state}")
    except agents.Refused as e:
        print(f"  {actor:<22} {action:<8} REFUSED: {e}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", help="folder to keep the demo files in")
    a = ap.parse_args()
    work = Path(a.keep) if a.keep else Path(tempfile.mkdtemp(prefix="atoms-agents-demo-"))
    work.mkdir(parents=True, exist_ok=True)
    try:
        members = agents.roster(HERE / "roster")
        rules = agents.load_rules(HERE / "rules.json")
        problems = agents.check_roster(members, {d["id"] for d in rules["departments"]}, rules["models"])
        listing = ", ".join(f"{n} ({m['kind']})" for n, m in members.items())
        print(f"roster: {listing}; check: {problems or 'OK'}")

        con = agents.connect(work / "agents.sqlite")
        print("\n1. A person asks; the rules route it at once (rules version stamped on the classify event).")
        rid = agents.add_request(con, "founder", "Build a test script for the example bracket",
                                 "Implement a script that logs the load cell during the static test.", "demo",
                                 members, rules)
        show(con, rid)
        print("   classify event actor:", agents.history(con, rid)[-1]["actor"])

        print("\n2. The assigned agent tries to start before approval, and tries to approve itself.")
        try_act(con, rid, "claim", "test-engineer", members, rules)
        try_act(con, rid, "approve", "test-engineer", members, rules)
        con.execute("UPDATE requests SET status='approved' WHERE id=?", (rid,))  # force the column behind the queue's back
        con.commit()
        try_act(con, rid, "claim", "test-engineer", members, rules)  # still refused: no approval in the log
        con.execute("UPDATE requests SET status='classified' WHERE id=?", (rid,))
        con.commit()

        print("\n3. The human approver approves; the agent works; a person accepts.")
        try_act(con, rid, "approve", "founder", members, rules)
        try_act(con, rid, "reassign", "reviewer", members, rules, priority=5)  # no 'reassign' permission
        try_act(con, rid, "claim", "reviewer", members, rules)  # routed to test-engineer, not to the reviewer
        try_act(con, rid, "claim", "test-engineer", members, rules)
        try_act(con, rid, "submit", "reviewer", members, rules, result="not my claim")  # only the assignee submits
        try_act(con, rid, "submit", "test-engineer", members, rules, result="script and a dry run log attached")
        try_act(con, rid, "accept", "test-engineer", members, rules)  # no agent accepts work
        try_act(con, rid, "accept", "founder", members, rules)
        agents.feedback(con, rid, "founder", 4, "clear, tested; name the units in the log header", members)
        print("   history:", " -> ".join(e["action"] for e in agents.history(con, rid)))
        st = agents.standing(con, members, rules)["test-engineer"]
        print(f"   test-engineer: done {st['done']}, average score {st['average']}, "
              f"can leave probation: {st['can_leave_probation']} (needs {rules['probation']['min_scored_jobs']} scored jobs)")

        print("\n4. Work order by Smith's rule (value / size) for three synthetic requests.")
        jobs = [{"id": "A", "created": "1", "priority": 3, "kind": "build"},
                {"id": "B", "created": "2", "priority": 3, "kind": "review"},
                {"id": "C", "created": "3", "priority": 5, "kind": "build"}]
        print("   " + ", ".join(f"{j['id']} ({j['kind']}, P{j['priority']}, score "
                                  f"{agents.wspt_score(j, rules):.3f})" for j in agents.order_queue(jobs, rules)))

        print("\n5. Staffing: a team sheet for one job (selection only; the prompt is kept in its own file, byte for byte).")
        prompt = work / "prompt.txt"
        prompt.write_bytes("Check the example bracket test plan.\r\nKeep it short!\n".encode("utf-8"))
        cfg = staffing.config(rules)
        sheet_path = work / "teams" / "example-sheet.json"
        bad = staffing.pick(sheet_path, prompt, [("founder", "approves the plan at the end"), ("reviewer", "short")],
                            "test-engineer", members, cfg, today="2026-01-01")
        print("   a bad selection writes nothing:", bad)
        staffing.pick(sheet_path, prompt, [("test-engineer", "owns the test procedure and its acceptance check"),
                                           ("requirements-engineer", "owns the requirement each test proves"),
                                           ("reviewer", "checks the plan against the requirements")],
                      "test-engineer", members, cfg, today="2026-01-01")
        sheet = staffing.load(sheet_path)
        for i, batch in enumerate(staffing.plan(sheet, cfg["parallel"]), 1):
            print(f"   run {i}: {' + '.join(batch)}")
        b = staffing.brief(sheet, "reviewer", members, cfg, HERE / "roster")
        print("   reviewer's brief carries the prompt unchanged:", staffing.read_prompt(prompt) in b)

        print("\n6. The log: verify, anchor the head in the project ledger, then tamper and detect.")
        print("   verify:", agents.verify_log(con, full=True))
        seq = agents.anchor_head(con, ledger_db=work / "ledger.sqlite")
        print(f"   head anchored in the ledger as event {seq}: {workqueue.head(con)[:16]}...")
        try:
            con.execute("UPDATE events SET actor='someone-else' WHERE seq=2")
        except sqlite3.DatabaseError as e:
            print("   UPDATE through SQL refused:", e)
        con.execute("DROP TRIGGER events_no_update")  # someone bypasses the database rule ...
        con.execute("UPDATE events SET detail=replace(detail, '\"priority\": 4', '\"priority\": 5') WHERE seq=2")
        con.commit()
        ok, n = agents.verify_log(con, full=True)
        print(f"   after raising the routed priority in event 2 behind the triggers: verify -> ({ok}, {n}): "
              f"{n} valid event(s), then a broken one")
        con.close()
    finally:
        if not a.keep:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
