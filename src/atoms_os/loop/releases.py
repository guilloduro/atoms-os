"""Releases of designs and of methods, and the two ways a result goes bad: stale and suspect.

* ``release(...)`` tags one feasible run as a version of an artifact (``bracket 1.0.0``), keeping only the inputs
  named in ``include``, and records what changed versus the previous release. Refused: an agent or an undeclared
  person, an infeasible or excluded run, a run that fails :func:`judge_runs` (re-judged against the approved goal:
  record intact against the ledger, every stage and check of the plan present and passed with the same test, every
  constraint recomputed from the stage outputs and met, design in the box), a suspect run (the project's issue
  register is always read), a stale run without a stated reason, a version that is not greater than the artifact's
  latest. The version check and the insert are one transaction.
* ``propose_release(...)`` is what an agent can do instead: the same checks, written to the ledger as a proposal; no
  release is made.
* ``release_method(stage, ...)`` records a method version with its fingerprint. Refused: a version not greater than
  the latest, or the same code as the latest release under a new number.
* ``stale(project, runs)``: for a method that has releases, runs computed with an older version than the latest
  ("newer method released: beam_fe 1.0.0 -> 1.1.0"), with a version that was never released, or with code whose
  fingerprint differs from the release of that version (judged by fingerprint, not only by label). Stale means
  "not the released, current method", not "wrong". A method with no release at all is never stale.
* ``suspect(project, runs, issues=..., bad_fingerprints=...)``: runs computed with code that has been found
  defective, read from the project's ``atoms_os.experiments`` issues register (``<project>/.atoms/issues.json``,
  always read), from any further register given (a path that does not exist is refused, not read as empty), or
  given as a set of bad method fingerprints. Suspect means "do not trust until re-run".
"""
from __future__ import annotations

import json
import re

from pathlib import Path

from ..experiments import issues as issue_register
from .stages import Refused, Stage, parse_version
from .store import LoopProject, canonical, now

_ARTIFACT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")


def _human_approver(project: LoopProject, actor: str, actor_type: str, what: str) -> None:
    if actor_type != "human":
        raise Refused(f"{actor} is an agent: only a declared human approver can {what}")
    if actor not in project.approvers:
        raise Refused(f"{actor} is not a declared approver of this project ({', '.join(project.approvers) or 'none'})")


# -- methods ------------------------------------------------------------------------------------------------------
def method_releases(project: LoopProject, method: str | None = None) -> list[dict]:
    con = project.connect()
    try:
        q = "SELECT * FROM method_releases" + (" WHERE method=?" if method else "") + " ORDER BY seq"
        rows = [dict(r) for r in con.execute(q, (method,) if method else ())]
    finally:
        con.close()
    for r in rows:
        r["files"] = json.loads(r["files"])
    return rows


def latest_method(project: LoopProject, method: str) -> dict | None:
    rows = method_releases(project, method)
    return max(rows, key=lambda r: parse_version(r["version"])) if rows else None


def release_method(project: LoopProject, stage: Stage, actor: str, actor_type: str, reason: str) -> dict:
    """Record ``stage.method`` at ``stage.version`` with the fingerprint of its current source files."""
    _human_approver(project, actor, actor_type, "release a method")
    if not reason or not reason.strip():
        raise Refused("a method release needs a reason (what changed and why)")
    files = stage.file_hashes()
    fp = stage.fingerprint(files)
    con = project.connect()
    try:
        con.execute("BEGIN IMMEDIATE")          # the version check and the insert are one transaction
        rows = con.execute("SELECT version, fingerprint FROM method_releases WHERE method=?",
                           (stage.method,)).fetchall()
        latest = dict(max(rows, key=lambda r: parse_version(r["version"]))) if rows else None
        if latest is not None:
            if parse_version(stage.version) <= parse_version(latest["version"]):
                raise Refused(f"method {stage.method} {stage.version} is not greater than the latest release "
                              f"{latest['version']}")
            if latest["fingerprint"] == fp:
                raise Refused(f"method {stage.method} {stage.version} has the same code as {latest['version']}: "
                              f"a new version needs changed code")
        con.execute("INSERT INTO method_releases(method, version, fingerprint, files, actor, reason, time) "
                    "VALUES (?,?,?,?,?,?,?)", (stage.method, stage.version, fp, canonical(files), actor, reason, now()))
        con.execute("COMMIT")
    except Refused:
        raise
    except Exception as e:
        raise Refused(str(e)) from None
    finally:
        if con.in_transaction:
            con.execute("ROLLBACK")
        con.close()
    project.emit(actor, "loop.method.release", f"loop/method/{stage.method}",
                 f"method {stage.method} {stage.version} released" +
                 (f" (was {latest['version']})" if latest else "") + f": {reason}", verdict="OK",
                 detail={"version": stage.version, "fingerprint": fp, "files": files})
    return {"method": stage.method, "version": stage.version, "fingerprint": fp, "files": files}


def check_methods(project: LoopProject, stages: list[Stage]) -> None:
    """Refuse to run code under a version number that was released with different code."""
    for s in stages:
        fp = s.fingerprint()
        for r in method_releases(project, s.method):
            if r["version"] == s.version and r["fingerprint"] != fp:
                raise Refused(f"method {s.method} {s.version} was released with fingerprint {r['fingerprint'][:12]}, "
                              f"but this code is {fp[:12]}: give the changed code a new version")


def _registers(project: LoopProject | None, issues) -> list[dict]:
    """The project's issues plus any given (a list, or the path of a register that must exist), one per id."""
    out: list[dict] = []
    if project is not None:
        out += issue_register.load(project.issues_file)
    if issues is not None:
        if not isinstance(issues, list):
            p = Path(issues)
            if not p.is_file():
                raise Refused(f"issues register {p} not found (a missing register is not an empty one)")
            issues = issue_register.load(p)
        out += issues
    seen, unique = set(), []
    for i in out:
        if i.get("id") not in seen:
            seen.add(i.get("id"))
            unique.append(i)
    return unique


def _stage_value(stages: dict, ref: str):
    name, out = ref.split(".", 1)
    return ((stages.get(name) or {}).get("outputs") or {}).get(out)


# -- the run, judged again against the approved goal ----------------------------------------------------------
def judge_runs(project: LoopProject, goal_name: str, runs: list[dict] | None = None) -> dict[int, list[str]]:
    """``{run_no: [problems]}`` for runs that do not hold up against the approved goal: a record that does not
    match the ledger, a stage or check of the plan missing, failed or changed, a stage that failed, a constraint
    recomputed from the stage outputs and not met, an objective that is not the stage output, a design outside the
    box or fixed inputs other than the goal's. Runs without problems are left out."""
    g = project.goal(goal_name)
    runs = project.runs(goal_name) if runs is None else runs
    integrity = project.run_problems(goal_name)
    plan = project.plan_of(goal_name) or {}
    planned = {s["name"]: s.get("checks") or {} for s in plan.get("pipeline", [])}
    names = {d.name: d for d in g.design_inputs}
    out: dict[int, list[str]] = {}
    for r in runs:
        why = []
        if r["run_no"] in integrity:
            why.append(integrity[r["run_no"]])
        stages = r.get("stages") or {}
        if not planned:
            why.append(f"goal {goal_name} has no plan: it never ran")
        for sname, checks in planned.items():
            st = stages.get(sname)
            if not st or "outputs" not in st:
                why.append(f"no result for stage {sname} of the plan")
                continue
            for cname, spec in checks.items():
                got = (st.get("checks") or {}).get(cname)
                if not got or got.get("test") != spec["test"] or not got.get("passed"):
                    why.append(f"check {sname}.{cname} ({spec['test']}) is missing, changed or failed in this run")
        for sname, st in stages.items():
            if st.get("error"):
                why.append(f"stage {sname} failed: {st['error']}")
            for cname, got in (st.get("checks") or {}).items():
                if not got.get("passed"):
                    why.append(f"check {sname}.{cname} failed")

        for c in g.constraints:
            v = _stage_value(stages, c.ref)
            if v is None:
                why.append(f"no value for constraint {c.text()}")
            elif not c.met(v):
                why.append(f"violates {c.text()} (actual {v:.4g} {c.unit})")
        obj = _stage_value(stages, g.objective)
        if obj is None or obj != r.get("objective"):
            why.append(f"objective {r.get('objective')} is not the stage output {g.objective} = {obj}")
        design = r.get("design") or {}
        if set(design) != set(names) or any(not (names[k].low <= v <= names[k].high) for k, v in design.items()
                                            if k in names):
            why.append(f"design {design} is not inside the design box of goal {goal_name}")
        if (r.get("fixed") or {}) != g.fixed:
            why.append("fixed inputs differ from the goal's")
        if why:
            out[r["run_no"]] = list(dict.fromkeys(why))
    return out


# -- stale and suspect --------------------------------------------------------------------------------------------
def stale(project: LoopProject, runs: list[dict]) -> list[dict]:
    """One entry per (run, stage) whose method has releases and which was computed with an older version than the
    latest, with a version that was never released, or with code that differs from the release of its version."""
    rel_cache: dict[str, list[dict]] = {}
    out = []
    for r in runs:
        for name, st in r.get("stages", {}).items():
            m = st["method"]
            if m not in rel_cache:
                rel_cache[m] = method_releases(project, m)
            rels = rel_cache[m]
            if not rels:
                continue
            lat = max(rels, key=lambda x: parse_version(x["version"]))
            same = {x["version"]: x for x in rels}.get(st["version"])
            if same is None:
                text = (f"method {m} {st['version']} was never released (released: "
                        f"{', '.join(x['version'] for x in rels)})")
            elif same["fingerprint"] != st["fingerprint"]:
                text = (f"code of {m} {st['version']} differs from its release (fingerprint "
                        f"{st['fingerprint'][:12]}, released {same['fingerprint'][:12]})")
            elif parse_version(st["version"]) < parse_version(lat["version"]):
                text = f"newer method released: {m} {st['version']} -> {lat['version']}"
            else:
                continue
            out.append({"goal": r["goal"], "run_no": r["run_no"], "stage": name, "method": m,
                        "ran": st["version"], "latest": lat["version"], "text": text})
    return out


def suspect(project: LoopProject | None, runs: list[dict], issues=None, bad_fingerprints=()) -> list[dict]:
    """One entry per (run, stage) computed with code known to be defective.

    The project's register (``project.issues_file``) is always read. ``issues``: a further list of issues
    (``atoms_os.experiments.issues.load(path)``) or the path of a further register, which must exist. A stage is
    affected when one of its source files has a content hash a register lists as bad (``issues.affected``
    decides). ``bad_fingerprints``: method fingerprints declared defective directly."""
    issues = _registers(project, issues)
    bad = set(bad_fingerprints)
    out = []
    for r in runs:
        for name, st in r.get("stages", {}).items():
            why = []
            if st["fingerprint"] in bad:
                why.append(f"method {st['method']} {st['version']} fingerprint {st['fingerprint'][:12]} is marked "
                           f"defective")
            if issues:
                ids = issue_register.affected({"origin": f"loop/{r['goal']}", "kind": "loop_run",
                                               "provenance": {"file_sha256": st["files"]}}, issues)
                if ids:
                    why.append(issue_register.label(ids, issues))
            if why:
                out.append({"goal": r["goal"], "run_no": r["run_no"], "stage": name, "method": st["method"],
                            "text": "; ".join(why)})
    return out


# -- design releases ----------------------------------------------------------------------------------------------
def releases(project: LoopProject, artifact: str | None = None) -> list[dict]:
    con = project.connect()
    try:
        q = "SELECT * FROM releases" + (" WHERE artifact=?" if artifact else "") + " ORDER BY seq"
        rows = [dict(r) for r in con.execute(q, (artifact,) if artifact else ())]
    finally:
        con.close()
    for r in rows:
        r["design"], r["changes"] = json.loads(r["design"]), json.loads(r["changes"])
    return rows


def _latest_release(project, artifact):
    rows = releases(project, artifact)
    return max(rows, key=lambda r: parse_version(r["version"])) if rows else None


def _prepare(project, artifact, version, goal, run_no, include, accept_stale, issues, bad_fingerprints) -> dict:
    """All the checks a release must pass, shared by release and propose_release."""
    if not _ARTIFACT.match(artifact or ""):
        raise Refused(f"artifact name {artifact!r} must be 1-80 letters, digits, '.', '_' or '-'")
    parse_version(version)
    r = project.run(goal, run_no)
    if r["status"] != "ok":
        raise Refused(f"run {goal}#{run_no} is {r['status']} ({r.get('reason')}): only a feasible run can be released")
    st = project.state(goal)
    if st not in ("running", "done"):
        raise Refused(f"goal {goal} is {st}: only runs of a running or done goal can be released")
    problems = judge_runs(project, goal, [r]).get(r["run_no"])
    if problems:
        raise Refused(f"run {goal}#{run_no} does not hold up against the approved goal: " + "; ".join(problems))
    bad = suspect(project, [r], issues=issues, bad_fingerprints=bad_fingerprints)
    if bad:
        raise Refused(f"run {goal}#{run_no} is suspect: {bad[0]['text']}")
    old = stale(project, [r])
    if old and not (accept_stale and accept_stale.strip()):
        raise Refused(f"run {goal}#{run_no} is stale ({old[0]['text']}): re-run it on the latest method, or give "
                      f"accept_stale with a reason")
    latest = _latest_release(project, artifact)
    if latest and parse_version(version) <= parse_version(latest["version"]):
        raise Refused(f"{artifact} {version} is not greater than the latest release {latest['version']}")
    g = project.goal(goal)
    units = {d.name: d.unit for d in g.design_inputs}
    values = dict(r["design"])
    for k, (v, u) in g.fixed.items():
        units[k], values[k] = u, v
    include = list(include)
    unknown = [k for k in include if k not in values]
    if not include or unknown:
        raise Refused(f"include must name inputs of the goal ({sorted(values)}); unknown: {unknown}")
    design = {k: [values[k], units[k]] for k in include}
    methods = {s: f"{st['method']} {st['version']}" for s, st in r["stages"].items()}
    changes = []
    if latest:
        prev = project.run(latest["goal"], latest["run_no"])
        for k in sorted(set(design) | set(latest["design"])):
            a, b = latest["design"].get(k), design.get(k)
            if a != b:
                changes.append(f"{k}: {a[0]:g} -> {b[0]:g} {b[1]}" if a and b else
                               f"{k}: {'added' if b else 'removed'}")
        for s in sorted(set(methods) | set(prev["stages"])):
            a = f"{prev['stages'][s]['method']} {prev['stages'][s]['version']}" if s in prev["stages"] else None
            b = methods.get(s)
            if a != b:
                if a and b and a.split()[0] == b.split()[0]:
                    changes.append(f"method {a} -> {b.split()[1]}")
                else:
                    changes.append(f"stage {s}: {a or 'added'} -> {b or 'removed'}")
        for ref, val in [(g.objective, r.get("objective"))]:
            pv = prev.get("objective")
            if pv != val and pv is not None and val is not None:
                changes.append(f"objective {ref}: {pv:.6g} -> {val:.6g}")
        if not changes:
            changes.append("no change in inputs, methods or objective")
    else:
        changes.append("first release")
    return {"artifact": artifact, "version": version, "goal": goal, "run_no": int(run_no), "design": design,
            "methods": methods, "objective": r.get("objective"), "changes": changes,
            "previous": latest["version"] if latest else None, "stale_accepted": accept_stale if old else None}


def release(project: LoopProject, artifact: str, version: str, goal: str, run_no: int, include,
            actor: str, actor_type: str, reason: str, accept_stale: str | None = None, issues=None,
            bad_fingerprints=()) -> dict:
    """Tag a feasible run as ``artifact`` at ``version``. Human approvers only."""
    _human_approver(project, actor, actor_type, "release a design")
    if not reason or not reason.strip():
        raise Refused("a release needs a reason")
    rel = _prepare(project, artifact, version, goal, run_no, include, accept_stale, issues, bad_fingerprints)
    con = project.connect()
    try:
        con.execute("BEGIN IMMEDIATE")          # the version check and the insert are one transaction
        versions = [r["version"] for r in con.execute("SELECT version FROM releases WHERE artifact=?", (artifact,))]
        now_latest = max(versions, key=parse_version) if versions else None
        if now_latest != rel["previous"]:
            raise Refused(f"{artifact} was released meanwhile (latest now {now_latest}, was {rel['previous']}); "
                          f"prepare the release again")
        con.execute("INSERT INTO releases(artifact, version, goal, run_no, design, changes, actor, reason, time) "
                    "VALUES (?,?,?,?,?,?,?,?,?)", (artifact, version, goal, int(run_no), canonical(rel["design"]),
                                                   canonical(rel["changes"]), actor, reason, now()))
        con.execute("COMMIT")
    except Refused:
        raise
    except Exception as e:
        raise Refused(str(e)) from None
    finally:
        if con.in_transaction:
            con.execute("ROLLBACK")
        con.close()
    project.emit(actor, "loop.release", f"loop/artifact/{artifact}",
                 f"{artifact} {version} released from {goal}#{run_no}: " + "; ".join(rel["changes"]), verdict="OK",
                 detail=dict(rel, reason=reason))
    return rel


def propose_release(project: LoopProject, artifact: str, version: str, goal: str, run_no: int, include,
                    actor: str, reason: str) -> dict:
    """What an agent may do: run every release check (the project's issue register included) and write a proposal
    to the ledger. No release is made; a human approver releases it with :func:`release`."""
    if not reason or not reason.strip():
        raise Refused("a release proposal needs a reason")
    rel = _prepare(project, artifact, version, goal, run_no, include, None, None, ())
    project.emit(actor, "loop.release.proposed", f"loop/artifact/{artifact}",
                 f"proposed {artifact} {version} from {goal}#{run_no} (needs a human approver)", verdict="PROPOSED",
                 detail=dict(rel, reason=reason))
    return dict(rel, status="proposed")
