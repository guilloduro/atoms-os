"""The engineering loop end to end on a synthetic bracket (all values are example values).

    python examples/loop/bracket/demo.py                      # in a temporary folder, removed afterwards
    python examples/loop/bracket/demo.py --workdir some/dir   # keep the project to inspect it

Steps: an agent drafts the goal, tries to approve it (refused), a person approves it; the plan is written; the runs
execute; excluded runs are listed with their reasons; the best design is hand-checked; the claims checker reads the
goal; bracket 1.0.0 is released; beam_fe 1.1.0 is released; the old runs are flagged stale; the best design is
re-run on 1.1.0; bracket 1.0.1 is released; the goal is closed with its limits; the ledger verifies.
"""
from __future__ import annotations

import argparse
import math
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[2] / "src"))     # run from a fresh clone without installing

import bracket  # noqa: E402

from atoms_os import ledger  # noqa: E402
from atoms_os.claims import check  # noqa: E402
from atoms_os.loop import (LoopProject, Refused, best, release, release_method, report, rerun, run_goal,  # noqa: E402
                           stale)

AGENT, HUMAN = "sizing-agent", "lead-engineer"


def say(step, text):
    print(f"[{step:>2}] {text}")


def table(runs):
    print("      #  phase    fid      b mm    h mm   mass kg  defl mm  stress MPa  f1 Hz  status")
    for r in runs:
        s = r["stages"]
        fe = s.get("beam_fe", {}).get("outputs", {})
        md = s.get("modal", {}).get("outputs", {})
        obj = float("nan") if r["objective"] is None else r["objective"]
        print(f"    {r['run_no']:>3}  {r['phase']:<8} {r['fidelity']:<6} {r['design']['b']:7.2f} {r['design']['h']:7.2f}"
              f"  {obj:7.4f}  {fe.get('tip_deflection', float('nan')):7.3f}  "
              f"{fe.get('max_stress', float('nan')):9.1f}  {md.get('f1', float('nan')):6.1f}  {r['status']}"
              + ("  (cache: " + ", ".join(r["cache_hits"]) + ")" if r["cache_hits"] else ""))


def hand_check(run):
    """Closed forms, independent of the FE code path: deflection, root stress, Rayleigh frequency."""
    b, h = run["design"]["b"] / 1e3, run["design"]["h"] / 1e3
    fx = {k: v[0] for k, v in run["fixed"].items()}
    A, I, c = b * h, b * h ** 3 / 12, h / 2
    P = fx["m_tip"] * 9.80665 * fx["n_g"]
    q = fx["rho"] * A * 9.80665 * fx["n_g"]
    L, E = fx["L"], fx["E"]
    defl = (P * L ** 3 / (3 * E * I) + q * L ** 4 / (8 * E * I)) * 1e3
    stress = (P * L + q * L ** 2 / 2) * c / I / 1e6
    f1 = math.sqrt(3 * E * I / (L ** 3 * (fx["m_tip"] + 0.2357 * fx["rho"] * A * L))) / (2 * math.pi)
    return fx["rho"] * A * L, defl, stress, f1


def main(workdir: Path) -> int:
    proj = LoopProject(workdir, approvers=[HUMAN])
    goal = bracket.goal()
    proj.draft(goal, actor=AGENT, actor_type="agent")
    say(1, f"{AGENT} (agent) drafted goal {goal.name}: minimize {goal.objective}, budget {goal.budget} runs")
    try:
        proj.approve(goal.name, actor=AGENT, actor_type="agent")
    except Refused as e:
        say(2, f"agent approves its own goal: REFUSED ({e})")
    try:
        run_goal(proj, goal.name, bracket.pipeline(), actor=AGENT, actor_type="agent")
    except Refused as e:
        say(2, f"agent runs the unapproved goal: REFUSED ({e})")
    proj.approve(goal.name, actor=HUMAN, actor_type="human", reason="scope and limits agreed (example)")
    say(3, f"{HUMAN} (human) approved goal sha256 {proj.approved_digest(goal.name)[:12]}")
    for s in bracket.stages("1.0.0"):
        release_method(proj, s, actor=HUMAN, actor_type="human", reason="first release (example)")
    say(4, "methods released: rect_section 1.0.0, beam_fe 1.0.0 (2 elements), beam_modal 1.0.0, "
           "cantilever_closed_form 1.0.0")

    result = run_goal(proj, goal.name, bracket.pipeline("1.0.0"), actor=AGENT, actor_type="agent", reserve=1)
    plan = result["plan"]
    say(5, "plan: " + ", ".join(f"{ph['name']} {ph['runs']}" for ph in plan["phases"])
        + f", reserve {plan['reserve']} (budget {plan['budget']}, seed {plan['seed']})")
    say(6, f"runs: {result['executed']} executed, {result['cache_runs']} from cache only")
    table(result["runs"])
    excluded = [r for r in result["runs"] if r["status"] != "ok"]
    say(7, f"{len(excluded)} runs excluded or infeasible:")
    for r in excluded:
        print(f"      run {r['run_no']:>2} {r['status']}: {r['reason']}")
    b = best(proj, goal.name)
    mass, defl, stress, f1 = hand_check(b)
    fe, md = b["stages"]["beam_fe"]["outputs"], b["stages"]["modal"]["outputs"]
    say(8, f"best: run {b['run_no']} ({b['phase']}, {b['fidelity']} fidelity) b = {b['design']['b']:.2f} mm, "
           f"h = {b['design']['h']:.2f} mm, mass {b['objective']:.4f} kg")
    agree = (abs(mass - b["objective"]) <= 1e-9 * mass and abs(defl - fe["tip_deflection"]) <= 0.01 * defl
             and abs(stress - fe["max_stress"]) <= 0.01 * stress and abs(f1 - md["f1"]) <= 0.02 * f1)
    print(f"      hand check: mass {mass:.4f} kg, deflection {defl:.3f} mm (FE {fe['tip_deflection']:.3f}), "
          f"root stress {stress:.1f} MPa (FE {fe['max_stress']:.1f}), f1 Rayleigh {f1:.1f} Hz (FE {md['f1']:.1f}): "
          + ("agrees (1 % on deflection and stress, 2 % on f1)" if agree else "DISAGREES"))
    if not agree:
        return 1
    findings = check(goal.to_claims())
    say(9, f"claims checker on the goal: {len(findings)} finding(s)")
    for f in findings:
        print(f"      {f['rule']}: {f['quantity']} {f.get('value', '')} ({f.get('kind', '')}, {f.get('source', '')})")
    rel = release(proj, "bracket", "1.0.0", goal.name, b["run_no"], include=["b", "h", "L"], actor=HUMAN,
                  actor_type="human", reason="best feasible design of the first search (example)")
    say(10, f"released bracket 1.0.0 from run {b['run_no']}: {'; '.join(rel['changes'])}")

    new = bracket.stages("1.1.0")
    release_method(proj, new[1], actor=HUMAN, actor_type="human",
                   reason="refine the mesh until converged; 1.0.0 reported unconverged root stress")
    say(11, "method released: beam_fe 1.0.0 -> 1.1.0")
    old = stale(proj, proj.runs(goal.name))
    say(12, f"stale: {len({e['run_no'] for e in old})} runs, e.g. run {old[0]['run_no']}: {old[0]['text']}")
    try:
        release(proj, "bracket", "1.0.1", goal.name, b["run_no"], include=["b", "h", "L"], actor=HUMAN,
                actor_type="human", reason="try to release a stale run")
    except Refused as e:
        say(12, f"release of a stale run: REFUSED ({str(e)[:110]}...)")
    r = rerun(proj, goal.name, b["run_no"], bracket.pipeline("1.1.0"), actor=AGENT)
    fe = r["stages"]["beam_fe"]["outputs"]
    say(13, f"re-run of run {b['run_no']} on beam_fe 1.1.0 -> run {r['run_no']} {r['status']}: "
            f"stress {fe['max_stress']:.2f} MPa on {fe['n_used']:.0f} elements, cache hits: {', '.join(r['cache_hits'])}")
    cur = best(proj, goal.name, current_only=True)
    rel = release(proj, "bracket", "1.0.1", goal.name, cur["run_no"], include=["b", "h", "L"], actor=HUMAN,
                  actor_type="human", reason="same design, checked on the converged method (example)")
    say(14, f"released bracket 1.0.1 from run {cur['run_no']}: {'; '.join(rel['changes'])}")
    proj.finish(goal.name, actor=AGENT, actor_type="agent", limits=bracket.LIMITS,
                summary=f"bracket 1.0.1 released, mass {cur['objective']:.4f} kg")
    say(15, f"goal {proj.state(goal.name)}, {len(bracket.LIMITS)} limits of the conclusion stated")
    ok, n = ledger.verify(db=proj.ledger_db)
    say(16, f"ledger verify: {'OK' if ok else 'BROKEN'} ({n} events)")
    (workdir / "REPORT.md").write_text(report(proj, goal.name), encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--workdir", help="keep the project in this (empty or new) folder")
    a = ap.parse_args()
    if a.workdir:
        sys.exit(main(Path(a.workdir)))
    with tempfile.TemporaryDirectory() as tmp:
        sys.exit(main(Path(tmp)))
