"""Regression tests for the adversarial review of atoms_os.loop: each test reproduces one way a rule was bypassed.
tmp_path only, synthetic toy pipelines."""
import functools
import hashlib
import importlib
import json
import sqlite3
import sys
import threading
import time

import pytest

from atoms_os import ledger
from atoms_os.experiments import issues as issue_register
from atoms_os.loop import (Check, Constraint, DesignInput, Goal, LoopProject, Pipeline, Refused, Stage, Var, best,
                           evaluate, release, release_method, releases, report, rerun, run_goal, stale, suspect)
from atoms_os.loop import mcp_server
from atoms_os.loop.__main__ import main as cli
from atoms_os.loop.store import canonical

relmod = importlib.import_module("atoms_os.loop.releases")    # the module (the package exports a function of that name)

HUMAN, AGENT = "lead", "bot"


def bowl(inp):
    x, y = inp["x"], inp["y"]
    return {"f": (x - 1.0) ** 2 + (y - 2.0) ** 2, "g": x + y, "resid": 1e-6 / inp["mesh"]}


def make_scaled(k):
    def scaled(inp):
        return {"f": k * inp["x"], "g": inp["y"], "resid": 0.0}
    return scaled


def stages(resid_limit=1e-3, checks=True, version="1.0.0", outputs=None, fn=bowl, high=None):
    return [Stage("bowl", "bowl", version, fn=fn, inputs={"x": Var("x", "m"), "y": Var("y", "m"), "mesh": 1.0},
                  outputs=outputs or {"f": "1", "g": "m", "resid": "1"}, high_fidelity=high,
                  checks=[Check("converged", f"resid <= {resid_limit}", kind="convergence")] if checks else [])]


def goal(name="toy", budget=4, g_max=3.5, constraints=True, **kw):
    cons = (Constraint("bowl.g", "<=", g_max, "m", owner="lead", reason="r", source="s"),) if constraints else ()
    return Goal(name=name, objective="bowl.f", sense="minimize", budget=budget, seed=1,
                design_inputs=(DesignInput("x", -2, 3, "m"), DesignInput("y", -1, 4, "m")), constraints=cons, **kw)


def approve(proj, g):
    proj.draft(g, actor=AGENT, actor_type="agent")
    proj.approve(g.name, actor=HUMAN, actor_type="human")


def ran(tmp_path, g=None, pipe=None):
    proj = LoopProject(tmp_path, approvers=[HUMAN])
    g = g or goal()
    approve(proj, g)
    run_goal(proj, g.name, Pipeline(pipe or stages()), actor=AGENT, actor_type="agent")
    return proj, g


# -- 1. a cache hit must not drop a constraint ---------------------------------------------------------------------
def test_cached_result_without_a_newly_declared_output_is_not_reused(tmp_path):
    proj = LoopProject(tmp_path, approvers=[HUMAN])
    approve(proj, goal("A", constraints=False))
    run_goal(proj, "A", Pipeline(stages(outputs={"f": "1", "resid": "1"})), AGENT, "agent")
    gb = goal("B", g_max=-100.0)
    approve(proj, gb)
    run_goal(proj, "B", Pipeline(stages()), AGENT, "agent")
    runs = proj.runs("B")
    assert runs and all(r["status"] == "infeasible" for r in runs)       # g = x + y > -100 everywhere
    assert all(r["executed"] and r["cache_hits"] == [] for r in runs[:3])
    assert all(c["actual"] is not None for r in runs for c in r["constraints"])


# -- 2. evaluate() keeps the approval, the budget, the approved goal and the box ----------------------------------
def test_evaluate_refuses_a_goal_that_is_not_running(tmp_path):
    proj = LoopProject(tmp_path, approvers=[HUMAN])
    g = goal()
    proj.draft(g, actor=AGENT, actor_type="agent")
    with pytest.raises(Refused, match="draft"):
        evaluate(proj, g, Pipeline(stages()), {"x": 1.0, "y": 2.0}, "map", "normal", AGENT)
    assert proj.runs("toy") == []


def test_evaluate_refuses_a_substituted_goal_and_a_design_outside_the_box(tmp_path):
    proj, g = ran(tmp_path, goal(budget=1))
    n0 = proj.executed_count("toy")
    fake = goal(budget=1000, constraints=False)
    with pytest.raises(Refused, match="not the approved goal"):
        evaluate(proj, fake, Pipeline(stages()), {"x": 0.5, "y": 0.5}, "manual", "normal", AGENT)
    with pytest.raises(Refused, match="not the approved goal"):
        proj.add_run(fake, dict(proj.runs("toy")[0]), AGENT)
    with pytest.raises(Refused, match="outside the design box"):
        evaluate(proj, g, Pipeline(stages()), {"x": 50.0, "y": 40.0}, "manual", "normal", AGENT)
    with pytest.raises(Refused, match="design inputs"):
        evaluate(proj, g, Pipeline(stages()), {"x": 0.5}, "manual", "normal", AGENT)
    assert proj.executed_count("toy") == n0 <= 1


# -- 3. release re-judges the run --------------------------------------------------------------------------------
def test_release_refuses_a_forged_run_without_stage_results(tmp_path):
    proj, g = ran(tmp_path)
    rec = {"phase": "confirm", "fidelity": "high", "design": {"x": 1.0, "y": 2.0}, "fixed": {}, "executed": False,
           "cache_hits": [], "stages": {}, "constraints": [], "objective": -1e9, "status": "ok", "feasible": True,
           "reason": "", "actor": AGENT}
    r = proj.add_run(g, rec, AGENT)
    assert best(proj, "toy", current_only=True)["run_no"] != r["run_no"]
    with pytest.raises(Refused, match="no result for stage bowl"):
        release(proj, "part", "1.0.0", "toy", r["run_no"], ["x", "y"], actor=HUMAN, actor_type="human", reason="r")


def test_a_pipeline_that_drops_a_check_of_the_plan_cannot_run_or_be_released(tmp_path):
    proj, g = ran(tmp_path, goal(budget=3), stages(resid_limit=1e-9))       # every run excluded
    assert {r["status"] for r in proj.runs("toy")} == {"excluded"}
    for pipe in (stages(checks=False), stages(resid_limit=1.0)):
        with pytest.raises(Refused, match="check bowl.converged"):
            rerun(proj, "toy", 1, Pipeline(pipe), actor=AGENT)
    # a record written around the pipeline, with the checks removed, is still refused at release
    rec = {k: v for k, v in proj.runs("toy")[0].items() if k not in ("goal", "run_no", "time", "sha256")}
    rec["stages"] = json.loads(json.dumps(rec["stages"]))
    rec["stages"]["bowl"]["checks"] = {}
    rec.update(status="ok", feasible=True, reason="", executed=False)
    r = proj.add_run(g, rec, AGENT)
    with pytest.raises(Refused, match="check bowl.converged"):
        release(proj, "part", "1.0.0", "toy", r["run_no"], ["x", "y"], actor=HUMAN, actor_type="human", reason="r")


def test_release_recomputes_the_constraints_from_the_stage_outputs(tmp_path):
    proj, g = ran(tmp_path, goal(g_max=-100.0))
    rec = {k: v for k, v in proj.runs("toy")[0].items() if k not in ("goal", "run_no", "time", "sha256")}
    rec.update(status="ok", feasible=True, reason="", executed=False)
    r = proj.add_run(g, rec, AGENT)
    with pytest.raises(Refused, match="violates bowl.g <= -100"):
        release(proj, "part", "1.0.0", "toy", r["run_no"], ["x", "y"], actor=HUMAN, actor_type="human", reason="r")


# -- 4. the suspect refusal is not opt-in ---------------------------------------------------------------------------
def _register(proj, run, path):
    bad = run["stages"]["bowl"]["files"]
    return issue_register.save([{"id": "EI-001", "title": "bowl wrong", "status": "open", "what": "w",
                                 "physics": "p", "effect": "e", "files": list(bad),
                                 "found_by": {"experiment": "x", "how": "h"},
                                 "bad_sha256": {k: [v] for k, v in bad.items()}}], path)


def test_project_issue_register_is_always_read_and_a_missing_register_is_refused(tmp_path, capsys):
    proj, g = ran(tmp_path)
    b = best(proj, "toy")
    _register(proj, b, proj.issues_file)
    assert suspect(proj, [b]) and "EI-001" in suspect(proj, [b])[0]["text"]
    with pytest.raises(Refused, match="suspect"):
        release(proj, "part", "1.0.0", "toy", b["run_no"], ["x", "y"], actor=HUMAN, actor_type="human", reason="r")
    args = ["release", "--project", str(tmp_path), "--goal", "toy", "--run", str(b["run_no"]), "--artifact", "part",
            "--version", "1.0.0", "--include", "x,y", "--actor", HUMAN, "--actor-type", "human", "--reason", "r"]
    assert cli(args) == 1 and "suspect" in capsys.readouterr().err
    assert releases(proj) == []
    with pytest.raises(Refused, match="not found"):
        suspect(proj, [b], issues=tmp_path / "issue.json")             # a misspelt path is not an empty register
    assert cli(args + ["--issues", str(tmp_path / "issue.json")]) == 1


# -- 5. approval cannot be forged without the approver ----------------------------------------------------------
def test_an_approval_event_from_anyone_else_does_not_approve(tmp_path):
    proj = LoopProject(tmp_path, approvers=[HUMAN])
    g = goal()
    proj.draft(g, actor=AGENT, actor_type="agent")
    ledger.emit(AGENT, "loop.goal.approved", "loop/goal/toy", "approved", verdict="OK",
                detail={"goal_sha256": g.digest()}, db=proj.ledger_db, root=proj.root)
    ledger.emit(HUMAN, "loop.goal.approved", "loop/goal/toy", "approved", verdict="OK",
                detail={"goal_sha256": "0" * 64, "actor_type": "human"}, db=proj.ledger_db, root=proj.root)
    assert proj.state("toy") == "draft" and proj.approved_digest("toy") is None
    with pytest.raises(Refused, match="nothing runs before"):
        run_goal(proj, "toy", Pipeline(stages()), actor=AGENT, actor_type="agent")
    ledger.emit(AGENT, "loop.goal.done", "loop/goal/toy", "done", verdict="OK", detail={"limits": ["x"]},
                db=proj.ledger_db, root=proj.root)
    assert proj.state("toy") == "draft"                                 # not a valid transition from draft


def test_approvers_are_anchored_in_the_ledger(tmp_path):
    LoopProject(tmp_path / "a", approvers=[HUMAN])
    cfg = tmp_path / "a" / ".atoms" / "loop" / "project.json"
    cfg.write_text(json.dumps({"approvers": [HUMAN, AGENT]}))
    with pytest.raises(Refused, match="ledger"):
        LoopProject(tmp_path / "a")
    blank = LoopProject(tmp_path / "b")
    blank.draft(goal(), actor=AGENT, actor_type="agent")
    with pytest.raises(Refused, match="before the first goal"):
        LoopProject(tmp_path / "b", approvers=[AGENT])
    assert LoopProject(tmp_path / "b").approvers == []


# -- 6. edited records are detected --------------------------------------------------------------------------------
def _tamper(proj, run_no, **changes):
    r = proj.run("toy", run_no)
    rec = {k: v for k, v in r.items() if k != "sha256"}
    rec.update(changes)
    sha = hashlib.sha256(canonical(rec).encode()).hexdigest()
    con = sqlite3.connect(proj.db)
    con.execute("DROP TRIGGER runs_no_update")
    con.execute("UPDATE runs SET status=?, record=?, sha256=? WHERE goal='toy' AND run_no=?",
                (rec["status"], canonical(rec), sha, run_no))
    con.commit()
    con.close()
    return rec


def test_an_edited_run_record_is_refused_and_not_used(tmp_path):
    proj, g = ran(tmp_path, goal(g_max=-100.0))
    _tamper(proj, 1, status="ok", feasible=True, reason="")
    assert ledger.verify(db=proj.ledger_db)[0]                         # the ledger itself is intact
    assert 1 in proj.run_problems("toy")
    with pytest.raises(Refused, match="does not match the ledger"):
        release(proj, "part", "1.0.0", "toy", 1, ["x", "y"], actor=HUMAN, actor_type="human", reason="r")
    assert best(proj, "toy", current_only=True) is None


def test_an_edited_stage_result_is_not_served_from_the_cache(tmp_path):
    proj, g = ran(tmp_path, goal(budget=4))
    r1 = proj.run("toy", 1)
    st = json.loads(json.dumps(r1["stages"]))
    st["bowl"]["outputs"]["f"] = -12345.0
    _tamper(proj, 1, stages=st, objective=-12345.0)
    r = rerun(proj, "toy", 1, Pipeline(stages()), actor=AGENT) if proj.executed_count("toy") < 4 else None
    if r is None:                                                       # budget used: the re-run is refused instead
        with pytest.raises(Refused):
            rerun(proj, "toy", 1, Pipeline(stages()), actor=AGENT)
    else:
        assert r["objective"] != -12345.0 and r["executed"]
    assert not list((tmp_path / ".atoms" / "loop").glob("cache/**/*.json"))


# -- 7. the cache key sees command arguments, closures and partials ------------------------------------------------
def test_command_arguments_are_part_of_the_method_fingerprint(tmp_path):
    script = tmp_path / "tool.py"
    script.write_text("import json,sys\nd=json.load(sys.stdin)\nk=float(sys.argv[1])\n"
                      "json.dump({'f': k*d['x']**2, 'g': d['y'], 'resid': 0.0}, sys.stdout)\n")

    def st(k):
        return [Stage("bowl", "bowl", "1.0.0", command=[sys.executable, str(script), k],
                      inputs={"x": Var("x", "m"), "y": Var("y", "m")}, outputs={"f": "1", "g": "m", "resid": "1"})]
    assert st("1")[0].fingerprint() != st("1000")[0].fingerprint()
    assert "tool.py" in json.dumps(st("1")[0].file_hashes()) and str(tmp_path) not in json.dumps(st("1")[0].identity())
    proj = LoopProject(tmp_path / "p", approvers=[HUMAN])
    approve(proj, goal("A", constraints=False))
    approve(proj, goal("B", constraints=False))
    ra = run_goal(proj, "A", Pipeline(st("1")), AGENT, "agent")
    rb = run_goal(proj, "B", Pipeline(st("1000")), AGENT, "agent")
    assert rb["executed"] == len(rb["runs"])
    assert [round(r["objective"] * 1000, 6) for r in ra["runs"]] == [round(r["objective"], 6) for r in rb["runs"]]


def test_closure_values_and_partials_are_part_of_the_fingerprint():
    a, b = stages(fn=make_scaled(1.0))[0], stages(fn=make_scaled(-50.0))[0]
    assert a.fingerprint() != b.fingerprint()
    assert stages(fn=make_scaled(1.0))[0].fingerprint() == a.fingerprint()
    p1 = stages(fn=functools.partial(lambda inp, k: bowl(inp), k=1))[0]
    p2 = stages(fn=functools.partial(lambda inp, k: bowl(inp), k=2))[0]
    assert p1.fingerprint() != p2.fingerprint()

    class Holder:
        pass

    def uses_object(inp, _h=Holder()):
        return bowl(inp)
    with pytest.raises(Refused, match="cannot be fingerprinted"):
        stages(fn=uses_object)
    with pytest.raises(Refused, match="plain function"):
        stages(fn=Holder)


# -- 8. stale is judged by the fingerprint, not only by the label ------------------------------------------------
def test_a_run_on_code_that_differs_from_the_released_method_is_stale(tmp_path):
    script = tmp_path / "tool.py"
    script.write_text("import json,sys\nd=json.load(sys.stdin)\n"
                      "json.dump({'f': d['x']**2, 'g': d['y'], 'resid': 0.0}, sys.stdout)\n")
    st = [Stage("bowl", "bowl", "1.0.0", command=[sys.executable, str(script)],
                inputs={"x": Var("x", "m"), "y": Var("y", "m")}, outputs={"f": "1", "g": "m", "resid": "1"})]
    proj, g = ran(tmp_path / "p", goal(constraints=False), st)
    old = proj.runs("toy")[0]
    script.write_text("import json,sys\nd=json.load(sys.stdin)\n"
                      "json.dump({'f': 1 - d['x']**2, 'g': d['y'], 'resid': 0.0}, sys.stdout)\n")
    release_method(proj, st[0], actor=HUMAN, actor_type="human", reason="fixed sign")
    found = stale(proj, [old])
    assert found and "differs from its release" in found[0]["text"]
    with pytest.raises(Refused, match="stale"):
        release(proj, "part", "1.0.0", "toy", old["run_no"], ["x", "y"], actor=HUMAN, actor_type="human", reason="r")
    later = Stage("bowl", "bowl", "9.9.9", command=[sys.executable, str(script)],
                  inputs={"x": Var("x", "m"), "y": Var("y", "m")}, outputs={"f": "1", "g": "m", "resid": "1"})
    fake = dict(old, stages={"bowl": dict(old["stages"]["bowl"], version="9.9.9")})
    assert "never released" in stale(proj, [fake])[0]["text"] and later.version == "9.9.9"


# -- 11. a done goal cannot be re-opened under the same name ---------------------------------------------------------
def test_a_goal_name_with_history_cannot_be_drafted_again(tmp_path):
    proj, g = ran(tmp_path, goal(g_max=100.0))
    proj.finish("toy", actor=AGENT, actor_type="agent", limits=["toy"])
    proj.goal_path("toy").unlink()
    with pytest.raises(Refused, match="was used before"):
        proj.draft(goal(g_max=-100.0), actor=AGENT, actor_type="agent")
    assert proj.state("toy") == "done"


# -- 12. releases are atomic ---------------------------------------------------------------------------------------
def test_concurrent_releases_never_store_a_lower_version_after_a_higher_one(tmp_path, monkeypatch):
    proj, g = ran(tmp_path)
    rn = best(proj, "toy")["run_no"]
    orig = relmod._latest_release

    def slow(project, artifact):
        v = orig(project, artifact)
        time.sleep(0.4)
        return v
    monkeypatch.setattr(relmod, "_latest_release", slow)
    errors = []

    def go(ver, delay):
        time.sleep(delay)
        try:
            release(proj, "part", ver, "toy", rn, ["x", "y"], actor=HUMAN, actor_type="human", reason=ver)
        except Refused as e:
            errors.append(str(e))
    ts = [threading.Thread(target=go, args=("2.0.0", 0.0)), threading.Thread(target=go, args=("1.5.0", 0.1))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert [r["version"] for r in releases(proj, "part")] == ["2.0.0"] and len(errors) == 1


# -- 13. checks that cannot fail ---------------------------------------------------------------------------------
@pytest.mark.parametrize("expr", ["mass == mass", "stress <= 1e400", "-1e999 < stress"])
def test_a_check_that_cannot_fail_is_refused(expr):
    with pytest.raises(ValueError, match="cannot fail"):
        Check("c", expr)


# -- 15. nits --------------------------------------------------------------------------------------------------------
def test_confirm_phase_is_skipped_without_high_fidelity_and_kept_with_it(tmp_path):
    proj, g = ran(tmp_path / "a", goal(budget=10))
    p = proj.plan_of("toy")
    assert p["phases"][2]["runs"] == 0 and "skipped" in p["phases"][2]["how"] and p["reserve"] >= 2
    assert not [r for r in proj.runs("toy") if r["phase"] == "confirm"]
    proj2, _ = ran(tmp_path / "b", goal(budget=10), stages(high={"mesh": 4.0}))
    conf = [r for r in proj2.runs("toy") if r["phase"] == "confirm"]
    assert conf and all(r["executed"] and r["fidelity"] == "high" for r in conf)


def test_report_best_design_is_a_current_run(tmp_path):
    src = tmp_path / "bowl_src.py"
    src.write_text("# v1\n")
    st1 = [Stage("bowl", "bowl", "1.0.0", fn=bowl, sources=[src], outputs={"f": "1", "g": "m", "resid": "1"},
                 inputs={"x": Var("x", "m"), "y": Var("y", "m"), "mesh": 1.0},
                 checks=[Check("converged", "resid <= 1e-3", kind="convergence")])]
    proj = LoopProject(tmp_path / "p", approvers=[HUMAN])
    approve(proj, goal(budget=6))
    release_method(proj, st1[0], actor=HUMAN, actor_type="human", reason="first")
    run_goal(proj, "toy", Pipeline(st1), AGENT, "agent", reserve=1)
    src.write_text("# v2\n")
    st2 = [Stage("bowl", "bowl", "1.1.0", fn=bowl, sources=[src], outputs={"f": "1", "g": "m", "resid": "1"},
                 inputs={"x": Var("x", "m"), "y": Var("y", "m"), "mesh": 1.0},
                 checks=[Check("converged", "resid <= 1e-3", kind="convergence")])]
    release_method(proj, st2[0], actor=HUMAN, actor_type="human", reason="v2")
    md = report(proj, "toy")
    assert "No current feasible run" in md and "stale or suspect" in md


def test_mcp_include_must_be_a_list_of_names(tmp_path):
    proj, g = ran(tmp_path)
    out = mcp_server.handle(proj, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "loop_propose_release", "arguments": {"artifact": "part", "version": "1.0.0", "goal": "toy",
                                                      "run_no": 1, "include": "xy", "reason": "r", "actor": AGENT}}})
    assert out["result"]["isError"] and "include" in out["result"]["content"][0]["text"]
    init = mcp_server.handle(proj, {"jsonrpc": "2.0", "id": 2, "method": "initialize",
                                    "params": {"protocolVersion": "2024-11-05"}})
    assert init["result"]["protocolVersion"] == "2024-11-05"


def test_cli_release_without_reason_is_a_usage_error(tmp_path, capsys):
    proj, g = ran(tmp_path)
    b = best(proj, "toy")
    rc = cli(["release", "--project", str(tmp_path), "--goal", "toy", "--run", str(b["run_no"]), "--artifact", "p",
              "--version", "1.0.0", "--include", "x", "--actor", HUMAN, "--actor-type", "human"])
    assert rc == 2 and "--reason" in capsys.readouterr().err
