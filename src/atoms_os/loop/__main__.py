"""Command line for a loop project folder. Read-only except ``release`` (human approvers only).

    python -m atoms_os.loop status  --project DIR
    python -m atoms_os.loop runs    --project DIR --goal NAME
    python -m atoms_os.loop best    --project DIR --goal NAME [--current]
    python -m atoms_os.loop stale   --project DIR [--goal NAME] [--issues FILE]
    python -m atoms_os.loop report  --project DIR --goal NAME [--issues FILE]
    python -m atoms_os.loop release --project DIR --goal NAME --run N --artifact A --version X.Y.Z
                                    --include b,h --actor NAME --actor-type human --reason TEXT [--issues FILE]

``runs``, ``best``, ``report`` and ``release`` need ``--goal``. The project's issue register
(``DIR/.atoms/issues.json``) is always read; ``--issues`` adds another one, which must exist.
Running a goal needs the pipeline, which is code; it is started from Python (see examples/loop/bracket/demo.py).
Exit status: 0 on success; 1 when a rule refused the action, when ``best`` finds no feasible run, or when ``stale``
finds stale or suspect runs (so it can fail a CI step); 2 on usage errors.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .releases import release, stale, suspect
from .report import report
from .search import best
from .stages import Refused
from .store import LoopProject


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atoms_os.loop", description="Inspect an atoms-os loop project.")
    ap.add_argument("command", choices=("status", "runs", "best", "release", "stale", "report"))
    ap.add_argument("--project", default=".", help="project folder (default: current folder)")
    ap.add_argument("--goal")
    ap.add_argument("--current", action="store_true", help="best: leave out stale and suspect runs")
    ap.add_argument("--issues", help="an atoms_os.experiments issues register (issues.json)")
    ap.add_argument("--run", type=int)
    ap.add_argument("--artifact")
    ap.add_argument("--version")
    ap.add_argument("--include", default="")
    ap.add_argument("--actor")
    ap.add_argument("--actor-type", choices=("human", "agent"))
    ap.add_argument("--reason", default="")
    a = ap.parse_args(argv)
    root = Path(a.project)
    if not (root / ".atoms" / "loop").is_dir():
        print(f"no loop project in {root}", file=sys.stderr)
        return 2
    proj = LoopProject(root)
    needs_goal = a.command in ("runs", "best", "report", "release")
    if needs_goal and not a.goal:
        print(f"{a.command} needs --goal", file=sys.stderr)
        return 2
    try:
        if a.command == "status":
            for name in proj.goals():
                runs = proj.runs(name)
                g = proj.goal(name)
                print(f"{name}: {proj.state(name)}, {sum(r['executed'] for r in runs)}/{g.budget} runs executed, "
                      f"{sum(r['status'] == 'ok' for r in runs)} feasible")
            return 0
        if a.command == "runs":
            for r in proj.runs(a.goal):
                design = " ".join(f"{k}={v:.4g}" for k, v in r["design"].items())
                obj = "" if r.get("objective") is None else f"{r['objective']:.5g}"
                print(f"{r['run_no']:>3} {r['phase']:<8} {design:<28} {obj:>10} {r['status']:<10} {r['reason'][:90]}")
            return 0
        if a.command == "best":
            b = best(proj, a.goal, current_only=a.current, issues=a.issues)
            if b is None:
                print("no feasible run")
                return 1
            print(f"run {b['run_no']} ({b['phase']}, {b['fidelity']}): "
                  + " ".join(f"{k}={v:.5g}" for k, v in b["design"].items()) + f" objective={b['objective']:.6g}")
            return 0
        if a.command == "stale":
            runs = proj.runs(a.goal) if a.goal else proj.runs()
            found = stale(proj, runs) + [dict(e, text="SUSPECT: " + e["text"])
                                         for e in suspect(proj, runs, issues=a.issues)]
            for e in found:
                print(f"{e['goal']}#{e['run_no']} {e['stage']}: {e['text']}")
            print(f"{len(found)} stale or suspect stage results")
            return 1 if found else 0
        if a.command == "report":
            sys.stdout.write(report(proj, a.goal, issues=a.issues))
            return 0
        missing = [k for k in ("run", "artifact", "version", "actor", "actor_type") if getattr(a, k) is None]
        if missing or not a.include or not a.reason.strip():
            print("release needs --run --artifact --version --include --actor --actor-type --reason", file=sys.stderr)
            return 2
        rel = release(proj, a.artifact, a.version, a.goal, a.run, [s for s in a.include.split(",") if s],
                      actor=a.actor, actor_type=a.actor_type, reason=a.reason, issues=a.issues)
        print(f"released {rel['artifact']} {rel['version']}: " + "; ".join(rel["changes"]))
        return 0
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
