"""The budgeted search: plan, map, refine, confirm. Deterministic for a given seed and the same results.

The plan is written to the ledger before the first run::

    map      Latin hypercube over the whole design box, about 45 % of the usable budget
    refine   Latin hypercube in a box of +-``shrink`` of each range around the best feasible design so far,
             clipped to the design box (the whole box again if nothing feasible was found)
    confirm  re-run the best feasible designs with the ``high_fidelity`` settings their stages declare; when no
             stage declares any, a re-run would only repeat cached results, so the phase is skipped and its runs
             go to the reserve (the plan written to the ledger says so)
    reserve  runs held back, for example to re-run the best design after a method release

The budget is a hard limit, enforced twice: before a run spends anything (the run is not started), and by the
database, which refuses to store an executed run past the approved budget. A run whose every stage is a cache hit
costs nothing and does not count; it is recorded and reported as a cache run.

Every run, through :func:`run_goal`, :func:`rerun` or :func:`evaluate`, is refused unless the goal is running, the
goal given is the approved goal, the design lies inside the approved design box, the pipeline fits the goal, no
stage runs changed code under a released version, and the pipeline keeps every stage and check of the plan with the
same test.
"""
from __future__ import annotations

import random

from .goal import Goal
from .releases import check_methods, judge_runs, stale, suspect
from .stages import Pipeline, Refused, Stage, Var, Wire
from .store import LoopProject


class BudgetExhausted(Refused):
    """The goal's run budget is used up."""


def plan(goal: Goal, reserve: int = 0, shrink: float = 0.25) -> dict:
    """Split the budget into phases. Pure function of the goal: the same goal gives the same plan."""
    if reserve < 0 or reserve >= goal.budget:
        raise Refused(f"reserve must be between 0 and budget - 1 ({goal.budget - 1})")
    usable = goal.budget - reserve
    if usable < 4:
        n_map, n_refine, n_confirm = usable, 0, 0
    else:
        n_map = max(2, round(0.45 * usable))
        n_confirm = min(3, max(1, round(0.15 * usable)))
        n_refine = usable - n_map - n_confirm
    return {"seed": goal.seed, "budget": goal.budget, "reserve": reserve, "shrink": shrink,
            "phases": [
                {"name": "map", "runs": n_map, "how": "Latin hypercube over the whole design box"},
                {"name": "refine", "runs": n_refine,
                 "how": f"Latin hypercube within +-{shrink:g} of each range around the best feasible design, "
                        f"clipped to the design box"},
                {"name": "confirm", "runs": n_confirm,
                 "how": "re-run the best feasible designs, at high fidelity where a stage declares it"}]}


def latin_hypercube(rng: random.Random, n: int, box: dict[str, tuple[float, float]]) -> list[dict]:
    """n points, one per stratum in every dimension. Values rounded to 9 significant digits."""
    cols = {}
    for name, (lo, hi) in box.items():
        perm = list(range(n))
        rng.shuffle(perm)
        cols[name] = [min(hi, max(lo, float(f"{lo + (perm[i] + rng.random()) / n * (hi - lo):.9g}")))
                      for i in range(n)]
    return [{name: cols[name][i] for name in box} for i in range(n)]


def _better(goal: Goal, a: float, b: float) -> bool:
    return a < b if goal.sense == "minimize" else a > b


def best(project: LoopProject, goal_name: str, current_only: bool = False, issues=None,
         bad_fingerprints=()) -> dict | None:
    """The best objective among feasible runs. Ties go to high fidelity, then to the later run. With
    ``current_only``, stale and suspect runs are left out, and so are runs that fail the release checks against the
    approved goal (an edited or forged record, a missing stage or check of the plan, a constraint not met)."""
    g = project.goal(goal_name)
    runs = [r for r in project.runs(goal_name) if r["status"] == "ok" and r.get("objective") is not None]
    if current_only:
        drop = {e["run_no"] for e in stale(project, runs)}
        drop |= {e["run_no"] for e in suspect(project, runs, issues=issues, bad_fingerprints=bad_fingerprints)}
        drop |= set(judge_runs(project, goal_name, runs))
        runs = [r for r in runs if r["run_no"] not in drop]
    if not runs:
        return None
    sign = 1 if g.sense == "minimize" else -1
    return min(runs, key=lambda r: (sign * r["objective"], r["fidelity"] != "high", -r["run_no"]))


# -- one run ------------------------------------------------------------------------------------------------------
def _resolve(stage: Stage, values: dict, upstream: dict, high: bool) -> dict:
    out = {}
    for name, spec in stage.inputs.items():
        if isinstance(spec, Var):
            out[name] = values[spec.name]
        elif isinstance(spec, Wire):
            out[name] = upstream[spec.stage][spec.output]
        else:
            out[name] = spec
    if high and stage.high_fidelity:
        out.update(stage.high_fidelity)
    return out


def check_plan(project: LoopProject, goal_name: str, pipeline: Pipeline) -> None:
    """Refuse a pipeline that drops a stage of the plan written before the first run, or drops or changes one of its
    checks: a run is judged by the checks the plan declared, with the same tests."""
    p = project.plan_of(goal_name)
    if not p:
        return
    for spec in p.get("pipeline", []):
        s = pipeline.by_name.get(spec["name"])
        if s is None:
            raise Refused(f"the pipeline drops stage {spec['name']} of the plan of goal {goal_name}")
        have = s.check_specs()
        for name, chk in (spec.get("checks") or {}).items():
            if have.get(name, {}).get("test") != chk["test"]:
                raise Refused(f"the pipeline drops or changes check {spec['name']}.{name} of the plan of goal "
                              f"{goal_name} (planned: {chk['test']}; now: {have.get(name, {}).get('test')})")


def check_design(goal: Goal, design: dict) -> None:
    """Refuse a design that does not name exactly the goal's design inputs, or lies outside the approved box."""
    names = {d.name for d in goal.design_inputs}
    if set(design) != names:
        raise Refused(f"a design must give exactly the design inputs {sorted(names)}, not {sorted(design)}")
    for d in goal.design_inputs:
        v = design[d.name]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not (d.low <= v <= d.high):
            raise Refused(f"design {d.name} = {v!r} {d.unit} is outside the design box [{d.low:g}, {d.high:g}] "
                          f"of goal {goal.name}")


def guard(project: LoopProject, goal: Goal, pipeline: Pipeline) -> Goal:
    """Everything a run needs before it may start; returns the approved goal."""
    approved = project.require_running(goal.name)
    if goal.digest() != approved.digest():
        raise Refused(f"the goal given for {goal.name} is not the approved goal (sha256 {approved.digest()[:12]})")
    approved.check_pipeline(pipeline)
    check_methods(project, pipeline.stages)
    check_plan(project, goal.name, pipeline)
    return approved


def evaluate(project: LoopProject, goal: Goal, pipeline: Pipeline, design: dict, phase: str, fidelity: str,
             actor: str) -> dict:
    """Run the pipeline on one design and append the run record. Refused unless the goal is running and ``goal`` is
    the approved goal, the design is in the box and the pipeline fits the goal and its plan (:func:`guard`). Raises
    BudgetExhausted before spending anything when the budget is used up."""
    goal = guard(project, goal, pipeline)
    check_design(goal, design)
    high = fidelity == "high"
    values = dict(design)
    values.update({k: v[0] for k, v in goal.fixed.items()})
    ident = {}
    for s in pipeline.stages:            # fingerprint once per run, before anything executes
        hashes = s.file_hashes()
        ident[s.name] = (hashes, s.fingerprint(hashes))
    anchors = project.run_anchors()

    def lookup(s, inputs):
        key = project.cache_key(s.name, s.method, ident[s.name][1], inputs, s.outputs)
        hit = project.cache_get(key, anchors)
        if hit is not None and set(hit) != set(s.outputs):
            hit = None
        return key, hit

    # dry pass on the cache only: is this run free?
    upstream, free = {}, True
    for s in pipeline.stages:
        hit = lookup(s, _resolve(s, values, upstream, high))[1]
        if hit is None:
            free = False
            break
        upstream[s.name] = hit
    if not free and project.executed_count(goal.name) >= goal.budget:
        raise BudgetExhausted(f"goal {goal.name}: budget of {goal.budget} runs is used up")

    upstream, stages, failures, hits = {}, {}, [], []
    error = None
    for s in pipeline.stages:
        inputs = _resolve(s, values, upstream, high)
        files, fp = ident[s.name]
        key, outputs = lookup(s, inputs)
        rec = {"method": s.method, "version": s.version, "fingerprint": fp, "files": files, "inputs": inputs,
               "cache_key": key}
        rec["cache_hit"] = outputs is not None
        if outputs is None:
            try:
                outputs = s.call(inputs)
            except Exception as e:      # a failing method excludes the run, with the reason
                rec["error"] = f"{type(e).__name__}: {e}"
                stages[s.name] = rec
                error = f"stage {s.name} failed: {rec['error']}"
                break
        else:
            hits.append(s.name)
        rec["outputs"] = outputs
        rec["checks"] = {}
        for chk in s.checks:
            ok, detail = chk.evaluate(outputs)
            rec["checks"][chk.name] = {"passed": ok, "kind": chk.kind, "detail": detail,
                                       "test": chk.test if isinstance(chk.test, str) else "callable"}
            if not ok:
                failures.append(f"fails {chk.kind} check {s.name}.{chk.name} ({detail})")
        stages[s.name] = rec
        upstream[s.name] = outputs

    def value(ref):
        st, out = ref.split(".", 1)
        return upstream.get(st, {}).get(out)

    cons, violated = [], []
    for c in goal.constraints:
        actual = value(c.ref)
        met = actual is not None and c.met(actual)
        cons.append({"ref": c.ref, "op": c.op, "value": c.value, "unit": c.unit, "kind": c.kind, "owner": c.owner,
                     "actual": actual, "met": met})
        if actual is None:
            failures.append(f"no value for constraint {c.text()}: output {c.ref} not produced")
        elif not met:
            violated.append(f"violates {c.text()} (actual {actual:.4g} {c.unit}, {c.kind}, owner {c.owner})")
    if value(goal.objective) is None:
        failures.append(f"objective {goal.objective} not produced")
    if error:
        status, reason = "excluded", error
    elif failures:
        status, reason = "excluded", "; ".join(failures)
    elif violated:
        status, reason = "infeasible", "; ".join(violated)
    else:
        status, reason = "ok", ""
    record = {"phase": phase, "fidelity": fidelity, "design": dict(design), "fixed": dict(goal.fixed),
              "executed": len(hits) < len(pipeline.stages) or error is not None, "cache_hits": hits,
              "stages": stages, "constraints": cons, "objective": value(goal.objective), "status": status,
              "feasible": status == "ok", "reason": reason, "actor": actor}
    return project.add_run(goal, record, actor)


# -- the loop ------------------------------------------------------------------------------------------------------
def run_goal(project: LoopProject, goal_name: str, pipeline: Pipeline, actor: str, actor_type: str,
             reserve: int = 0, shrink: float = 0.25) -> dict:
    """Plan, then map, refine and confirm. Refused unless the goal is approved and unchanged since approval."""
    g = project.goal(goal_name)
    g.check_pipeline(pipeline)
    check_methods(project, pipeline.stages)
    p = plan(g, reserve=reserve, shrink=shrink)
    high = any(s.high_fidelity for s in pipeline.stages)
    if not high and p["phases"][2]["runs"]:
        p["reserve"] += p["phases"][2]["runs"]
        p["phases"][2] = {"name": "confirm", "runs": 0,
                          "how": "skipped: no stage declares high_fidelity, so a re-run would only repeat cached "
                                 "results; its runs go to the reserve"}
    p["pipeline"] = pipeline.describe()
    project.start(goal_name, actor, actor_type, p)
    rng = random.Random(g.seed)
    box = {d.name: (d.low, d.high) for d in g.design_inputs}
    done: list[dict] = []
    stopped = None
    try:
        n_map, n_refine, n_confirm = (ph["runs"] for ph in p["phases"])
        for x in latin_hypercube(rng, n_map, box) if n_map else []:
            done.append(evaluate(project, g, pipeline, x, "map", "normal", actor))
        if n_refine:
            b = best(project, goal_name)
            if b is not None:
                small = {}
                for d in g.design_inputs:
                    half = shrink * (d.high - d.low)
                    c = b["design"][d.name]
                    small[d.name] = (max(d.low, c - half), min(d.high, c + half))
            else:
                small = box
            for x in latin_hypercube(rng, n_refine, small):
                done.append(evaluate(project, g, pipeline, x, "refine", "normal", actor))
        if n_confirm:
            sign = 1 if g.sense == "minimize" else -1
            seen, picks = set(), []
            for r in sorted((r for r in project.runs(goal_name) if r["status"] == "ok"),
                            key=lambda r: (sign * r["objective"], r["run_no"])):
                key = tuple(sorted(r["design"].items()))
                if key not in seen:
                    seen.add(key)
                    picks.append(r["design"])
            for x in picks[:n_confirm]:
                done.append(evaluate(project, g, pipeline, x, "confirm", "high", actor))
    except BudgetExhausted as e:
        stopped = str(e)
        project.emit(actor, "loop.budget", f"loop/goal/{goal_name}", stopped, verdict="STOP")
    return {"plan": p, "runs": done, "executed": sum(r["executed"] for r in done),
            "cache_runs": sum(not r["executed"] for r in done), "stopped": stopped}


def rerun(project: LoopProject, goal_name: str, run_no: int, pipeline: Pipeline, actor: str,
          fidelity: str | None = None) -> dict:
    """Run the design of an earlier run again on ``pipeline`` (for example after a method release). Counts
    against the budget unless every stage is a cache hit."""
    g = project.require_running(goal_name)
    old = project.run(goal_name, run_no)
    return evaluate(project, g, pipeline, old["design"], "rerun", fidelity or old["fidelity"], actor)
