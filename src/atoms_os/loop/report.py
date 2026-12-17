"""A plain Markdown report of one goal, read from the ledger and the run store (never from loose files)."""
from __future__ import annotations

from .releases import method_releases, releases, stale, suspect
from .search import best
from .store import LoopProject


def _fmt(v, digits=4):
    return "" if v is None else f"{v:.{digits}g}"


def report(project: LoopProject, goal_name: str, issues=None, bad_fingerprints=()) -> str:
    g = project.goal(goal_name)
    st = project.state(goal_name)
    runs = project.runs(goal_name)
    names = [d.name for d in g.design_inputs]
    L = [f"# Goal {g.name}", ""]
    if g.statement:
        L += [f"> {g.statement}", ""]
    L += [f"State: **{st}**. Goal sha256 `{g.digest()[:16]}`; approved sha256 "
          f"`{(project.approved_digest(goal_name) or 'not approved')[:16]}`.", "",
          "## Goal card", "",
          f"- Objective: {g.sense} `{g.objective}`",
          f"- Budget: {g.budget} runs, seed {g.seed}",
          "- Design inputs: " + ", ".join(f"{d.name} in [{d.low:g}, {d.high:g}] {d.unit}" for d in g.design_inputs),
          "- Fixed inputs: " + (", ".join(f"{k} = {v[0]:g} {v[1]}" for k, v in g.fixed.items()) or "none"), "",
          "| constraint | kind | owner | reason | source |", "|---|---|---|---|---|"]
    L += [f"| `{c.text()}` | {c.kind} | {c.owner} | {c.reason} | {c.source} |" for c in g.constraints]
    L += ["", "History:", ""]
    for e in project.history(goal_name):
        L.append(f"- {e['time']} {e['action'].rsplit('.', 1)[1]} by {e['actor']}"
                 f" ({e['detail'].get('actor_type', '?')}): {e['summary']}")
    p = project.plan_of(goal_name)
    L += ["", "## Plan", ""]
    if p:
        L += [f"Budget {p['budget']}, reserve {p['reserve']}, seed {p['seed']}.", "",
              "| phase | runs | how |", "|---|---|---|"]
        L += [f"| {ph['name']} | {ph['runs']} | {ph['how']} |" for ph in p["phases"]]
        L += ["", "Pipeline: " + " -> ".join(f"{s['name']} ({s['method']} {s['version']})" for s in p["pipeline"])]
    else:
        L.append("Not started.")
    executed = sum(r["executed"] for r in runs)
    L += ["", "## Runs", "",
          f"{len(runs)} runs recorded, {executed} executed (budget {g.budget}), "
          f"{len(runs) - executed} served entirely from the cache.", "",
          "| # | phase | fidelity | " + " | ".join(names) + " | objective | status | cache hits | methods |",
          "|" + "---|" * (6 + len(names))]
    for r in runs:
        meth = ", ".join(f"{s['method']} {s['version']}" for s in r["stages"].values())
        L.append(f"| {r['run_no']} | {r['phase']} | {r['fidelity']} | " +
                 " | ".join(_fmt(r["design"][n]) for n in names) +
                 f" | {_fmt(r.get('objective'))} | {r['status']} | {', '.join(r['cache_hits']) or '-'} | {meth} |")
    bad = [r for r in runs if r["status"] != "ok"]
    L += ["", "## Excluded and infeasible runs", ""]
    L += [f"- run {r['run_no']} {r['status']}: {r['reason']}" for r in bad] or ["None."]
    b = best(project, goal_name, current_only=True, issues=issues, bad_fingerprints=bad_fingerprints)
    b_any = best(project, goal_name)
    L += ["", "## Best feasible design", "",
          "The best run that is current: not stale, not suspect, and holding up against the approved goal.", ""]
    if b_any and (b is None or b_any["run_no"] != b["run_no"]):
        L += [f"Run {b_any['run_no']} has a better objective ({_fmt(b_any['objective'], 6)}) but is stale or suspect, "
              f"or fails the release checks; re-run it on the current methods before trusting it.", ""]
    if b:
        L += [f"Run {b['run_no']} ({b['phase']}, {b['fidelity']} fidelity): " +
              ", ".join(f"{n} = {b['design'][n]:.4g} {d.unit}" for n, d in zip(names, g.design_inputs)) +
              f"; {g.objective} = {_fmt(b['objective'], 6)}.", ""]
        L += [f"- `{c['ref']} {c['op']} {c['value']:g} {c['unit']}`: actual {_fmt(c['actual'])} ({c['kind']})"
              for c in b["constraints"]]
    else:
        L.append("No current feasible run." if b_any else "No feasible run.")
    lims = project.limits(goal_name)
    L += ["", "## Limits of the conclusion", ""]
    L += [f"- {x}" for x in lims] or ["Not stated yet (the goal cannot be marked done without them)."]
    rels = [r for r in releases(project) if r["goal"] == goal_name]
    L += ["", "## Releases", ""]
    for r in rels:
        L.append(f"- {r['artifact']} {r['version']} from run {r['run_no']} by {r['actor']}: "
                 + ", ".join(f"{k} = {v[0]:.4g} {v[1]}" for k, v in r["design"].items())
                 + ". Changes: " + "; ".join(r["changes"]))
    if not rels:
        L.append("None.")
    used = {s["method"] for r in runs for s in r["stages"].values()}
    mrel = [m for m in method_releases(project) if m["method"] in used]
    L += ["", "## Method releases", ""]
    L += [f"- {m['method']} {m['version']} (fingerprint `{m['fingerprint'][:12]}`): {m['reason']}" for m in mrel] \
        or ["None."]
    old = stale(project, runs)
    sus = suspect(project, runs, issues=issues, bad_fingerprints=bad_fingerprints)
    L += ["", "## Stale and suspect runs", ""]
    L += [f"- run {e['run_no']} stale: {e['text']}" for e in old]
    L += [f"- run {e['run_no']} SUSPECT: {e['text']}" for e in sus]
    if not old and not sus:
        L.append("None.")
    return "\n".join(L) + "\n"
