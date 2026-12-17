"""Acceptance checks for atoms_os.loop: the rules are code that refuses. tmp_path only, synthetic toy pipelines."""
import json
import sqlite3
import sys

import pytest

from atoms_os import ledger
from atoms_os.claims import check
from atoms_os.experiments import issues as issue_register
from atoms_os.loop import (BudgetExhausted, Check, Constraint, DesignInput, Goal, LoopProject, Pipeline, Refused,
                           Stage, Var, Wire, best, check_methods, evaluate, latin_hypercube, plan, propose_release,
                           release, release_method, releases, report, rerun, run_goal, stale, suspect)
from atoms_os.loop.checks import parse

HUMAN, AGENT = "lead", "bot"
CALLS = {"n": 0}


# -- a toy pipeline: one bowl-shaped "analysis" and a downstream stage ---------------------------------------------
def bowl(inp):
    CALLS["n"] += 1
    x, y = inp["x"], inp["y"]
    return {"f": (x - 1.0) ** 2 + (y - 2.0) ** 2 + inp["offset"], "g": x + y, "resid": 1e-6 * inp["mesh"] ** -1}


def scale(inp):
    CALLS["n"] += 1
    return {"cost": 10.0 * inp["f"]}


def toy_stages(version="1.0.0", resid_limit=1e-3, high=None, sources=()):
    return [Stage("bowl", "bowl", version, fn=bowl, sources=list(sources),
                  inputs={"x": Var("x", "m"), "y": Var("y", "m"), "offset": Var("offset", "1"), "mesh": 1.0},
                  outputs={"f": "1", "g": "m", "resid": "1"},
                  checks=[Check("converged", f"resid <= {resid_limit}", kind="convergence")], high_fidelity=high),
            Stage("cost", "cost", "1.0.0", fn=scale, inputs={"f": Wire("bowl.f", "1")}, outputs={"cost": "EUR"})]


def toy_goal(name="toy", budget=10, seed=1, kind="requirement", g_max=3.5):
    return Goal(name=name, objective="cost.cost", sense="minimize", budget=budget, seed=seed,
                design_inputs=(DesignInput("x", -2, 3, "m"), DesignInput("y", -1, 4, "m")),
                fixed={"offset": [0.5, "1"]},
                constraints=(Constraint("bowl.g", "<=", g_max, "m", owner="lead", reason="fits the box (example)",
                                        source="example", kind=kind),))


def approved(tmp_path, goal=None, **kw):
    proj = LoopProject(tmp_path, approvers=[HUMAN])
    goal = goal or toy_goal(**kw)
    proj.draft(goal, actor=AGENT, actor_type="agent")
    proj.approve(goal.name, actor=HUMAN, actor_type="human")
    return proj, goal


# -- checks and stages ---------------------------------------------------------------------------------------------
def test_check_grammar_compares_outputs_and_refuses_anything_else():
    c = Check("c", "resid <= 1e-3")
    assert c.evaluate({"resid": 1e-4})[0] and not c.evaluate({"resid": 1e-2})[0]
    assert "needs resid <= 1e-3" in c.evaluate({"resid": 1e-2})[1]
    assert not c.evaluate({})[0]                                        # missing output fails, with a reason
    assert not c.evaluate({"resid": float("nan")})[0]
    assert parse("2 > a") == (2.0, ">", "a")
    for bad in ["__import__('os').system('x') == 0", "a <= b <= c", "a + 1 < 2", "1 < 2", "a =< 1", ""]:
        with pytest.raises(ValueError):
            Check("c", bad)
    assert Check("fn", lambda o: o["a"] > 0).evaluate({"a": 1})[0]
    assert not Check("fn", lambda o: o["missing"] > 0).evaluate({"a": 1})[0]


def test_stage_declaration_is_checked():
    with pytest.raises(Refused, match="MAJOR.MINOR.PATCH"):
        Stage("s", "m", "1.0", fn=bowl, inputs={}, outputs={"f": "1"})
    with pytest.raises(Refused, match="exactly one of fn or command"):
        Stage("s", "m", "1.0.0", fn=bowl, command=["x"], inputs={}, outputs={"f": "1"})
    with pytest.raises(Refused, match="undeclared output"):
        Stage("s", "m", "1.0.0", fn=bowl, inputs={}, outputs={"f": "1"}, checks=[Check("c", "g < 1")])
    with pytest.raises(Refused, match="high_fidelity may only override a literal"):
        Stage("s", "m", "1.0.0", fn=bowl, inputs={"x": Var("x")}, outputs={"f": "1"}, high_fidelity={"x": 2})
    with pytest.raises(Refused, match="unit"):
        Stage("s", "m", "1.0.0", fn=bowl, inputs={}, outputs={"f": ""})


def test_pipeline_refuses_cycles_dangling_wires_and_unit_mismatch():
    def st(name, wires, outputs=None):
        return Stage(name, "m", "1.0.0", fn=bowl, inputs={k: Wire(v) for k, v in wires.items()},
                     outputs=outputs or {"o": "1"})
    with pytest.raises(Refused, match="cycle"):
        Pipeline([st("a", {"i": "b.o"}), st("b", {"i": "a.o"})])
    with pytest.raises(Refused, match="dangling wire.*no stage c"):
        Pipeline([st("a", {"i": "c.o"})])
    with pytest.raises(Refused, match="has no output p"):
        Pipeline([st("a", {}), st("b", {"i": "a.p"})])
    a = Stage("a", "m", "1.0.0", fn=bowl, inputs={}, outputs={"o": "m"})
    b = Stage("b", "m", "1.0.0", fn=bowl, inputs={"i": Wire("a.o", "mm")}, outputs={"o": "1"})
    with pytest.raises(Refused, match="unit mismatch"):
        Pipeline([a, b])
    p = Pipeline([st("b", {"i": "a.o"}), st("a", {})])                  # declared out of order
    assert [s.name for s in p.stages] == ["a", "b"]


def test_command_stage_glue_and_its_failure_is_an_excluded_run(tmp_path):
    good = tmp_path / "double.py"
    good.write_text("import json,sys\nd=json.load(sys.stdin)\njson.dump({'y': 2*d['x']}, sys.stdout)\n")
    bad = tmp_path / "broken.py"
    bad.write_text("import sys\nsys.exit('solver diverged')\n")
    s = Stage("d", "double", "1.0.0", command=[sys.executable, str(good)], inputs={"x": Var("x", "m")},
              outputs={"y": "m"})
    assert s.call({"x": 2.5}) == {"y": 5.0}
    assert list(s.file_hashes()) == ["double.py"]                       # file names only, no local paths
    g = Goal(name="glue", objective="d.y", sense="minimize", budget=3,
             design_inputs=(DesignInput("x", 0, 1, "m"),))
    proj, _ = approved(tmp_path / "p", goal=g)
    broken = Stage("d", "double", "1.0.0", command=[sys.executable, str(bad)], inputs={"x": Var("x", "m")},
                   outputs={"y": "m"})
    res = run_goal(proj, "glue", Pipeline([broken]), actor=AGENT, actor_type="agent")
    assert res["executed"] == 3
    assert all(r["status"] == "excluded" and "solver diverged" in r["reason"] for r in res["runs"])


# -- goal ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("field,value,msg", [("owner", "", "no owner"), ("owner", "  ", "no owner"),
                                             ("reason", "", "no reason"), ("source", "", "no source"),
                                             ("kind", "wish", "kind"), ("op", "!=", "operator")])
def test_constraint_without_owner_reason_or_source_is_refused(field, value, msg):
    kw = dict(ref="s.o", op="<=", value=1.0, unit="m", owner="lead", reason="why", source="where")
    kw[field] = value
    with pytest.raises(Refused, match=msg):
        Constraint(**kw)


def test_goal_must_fit_the_pipeline():
    p = Pipeline(toy_stages())
    toy_goal().check_pipeline(p)
    wrong_unit = Goal(name="t", objective="cost.cost", sense="minimize",
                      design_inputs=(DesignInput("x", 0, 1, "mm"), DesignInput("y", 0, 1, "m")),
                      fixed={"offset": [0, "1"]})
    with pytest.raises(Refused, match="input x is in mm but a stage expects m"):
        wrong_unit.check_pipeline(p)
    missing = Goal(name="t", objective="cost.nope", sense="minimize",
                   design_inputs=(DesignInput("x", 0, 1, "m"), DesignInput("y", 0, 1, "m")))
    with pytest.raises(Refused) as e:
        missing.check_pipeline(p)
    assert "objective cost.nope" in str(e.value) and "neither varies nor fixes" in str(e.value)


def test_goal_claims_flag_a_recommendation_used_as_a_hard_constraint():
    findings = check(toy_goal(kind="recommendation").to_claims())
    assert [f["rule"] for f in findings] == ["soft_used_as_hard"]
    assert findings[0]["quantity"] == "bowl.g" and "loop goal toy" in findings[0]["used_as"]
    assert check(toy_goal().to_claims()) == []
    assert Goal.from_dict(json.loads(json.dumps(toy_goal().to_dict()))) == toy_goal()


# -- lifecycle -------------------------------------------------------------------------------------------------------
def test_agent_cannot_approve_and_only_a_declared_human_can(tmp_path):
    proj = LoopProject(tmp_path, approvers=[HUMAN])
    proj.draft(toy_goal(), actor=AGENT, actor_type="agent")
    with pytest.raises(Refused, match="agent"):
        proj.approve("toy", actor=AGENT, actor_type="agent")
    with pytest.raises(Refused, match="agent"):
        proj.approve("toy", actor=HUMAN, actor_type="agent")
    with pytest.raises(Refused, match="not a declared approver"):
        proj.approve("toy", actor="someone", actor_type="human")
    assert proj.state("toy") == "draft"
    refused = [e for e in proj.history("toy") if e["verdict"] == "REFUSED"]
    assert len(refused) == 3                                            # refused attempts are on the record
    proj.approve("toy", actor=HUMAN, actor_type="human")
    assert proj.state("toy") == "approved"
    with pytest.raises(Refused, match="only a draft"):
        proj.approve("toy", actor=HUMAN, actor_type="human")
    with pytest.raises(Refused, match="already declared"):
        LoopProject(tmp_path, approvers=["someone-else"])
    blank = LoopProject(tmp_path / "blank")                             # opened first without approvers
    assert blank.approvers == [] and LoopProject(tmp_path / "blank", approvers=[HUMAN]).approvers == [HUMAN]
    assert LoopProject(tmp_path).approvers == [HUMAN]


def test_nothing_runs_before_approval(tmp_path):
    proj = LoopProject(tmp_path, approvers=[HUMAN])
    proj.draft(toy_goal(), actor=AGENT, actor_type="agent")
    CALLS["n"] = 0
    with pytest.raises(Refused, match="nothing runs before a human approves"):
        run_goal(proj, "toy", Pipeline(toy_stages()), actor=AGENT, actor_type="agent")
    with pytest.raises(Refused, match="draft"):
        rerun(proj, "toy", 1, Pipeline(toy_stages()), actor=AGENT)
    assert CALLS["n"] == 0 and proj.runs("toy") == []


def test_goal_changed_after_approval_cannot_run_and_cannot_be_redrafted(tmp_path):
    proj, g = approved(tmp_path)
    path = proj.goal_path("toy")
    d = json.loads(path.read_text())
    d["budget"] = 1000
    path.write_text(json.dumps(d))
    with pytest.raises(Refused, match="changed after it was approved"):
        run_goal(proj, "toy", Pipeline(toy_stages()), actor=AGENT, actor_type="agent")
    with pytest.raises(Refused, match="already exists"):
        proj.draft(toy_goal(budget=1000), actor=AGENT, actor_type="agent")


def test_done_needs_the_limits_of_the_conclusion(tmp_path):
    proj, g = approved(tmp_path)
    with pytest.raises(Refused, match="only a running goal"):
        proj.finish("toy", actor=HUMAN, actor_type="human", limits=["x"])
    run_goal(proj, "toy", Pipeline(toy_stages()), actor=AGENT, actor_type="agent")
    for empty in ([], ["", "  "], None):
        with pytest.raises(Refused, match="limits of the conclusion"):
            proj.finish("toy", actor=AGENT, actor_type="agent", limits=empty)
    proj.finish("toy", actor=AGENT, actor_type="agent", limits=["toy bowl, not physics"])
    assert proj.state("toy") == "done" and proj.limits("toy") == ["toy bowl, not physics"]
    with pytest.raises(Refused, match="only while it is running"):
        rerun(proj, "toy", 1, Pipeline(toy_stages()), actor=AGENT)
    actions = [e["action"].rsplit(".", 1)[1] for e in proj.history("toy") if e["verdict"] != "REFUSED"]
    assert actions == ["draft", "approved", "running", "done"]


# -- search ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("budget", [1, 2, 3, 4, 5, 8, 13, 24])
def test_plan_uses_exactly_the_usable_budget(budget):
    for reserve in range(0, min(budget, 3)):
        p = plan(toy_goal(budget=budget), reserve=reserve)
        assert sum(ph["runs"] for ph in p["phases"]) == budget - reserve
        assert all(ph["runs"] >= 0 for ph in p["phases"])


def test_latin_hypercube_has_one_point_per_stratum():
    import random
    pts = latin_hypercube(random.Random(3), 7, {"x": (0.0, 7.0), "y": (10.0, 17.0)})
    for k, lo in (("x", 0.0), ("y", 10.0)):
        assert sorted(int(p[k] - lo) for p in pts) == list(range(7))


@pytest.mark.parametrize("seed", [0, 1, 2])
@pytest.mark.parametrize("budget,reserve", [(1, 0), (2, 1), (3, 0), (5, 2), (8, 0), (13, 3)])
def test_budget_is_never_exceeded(tmp_path, seed, budget, reserve):
    proj, g = approved(tmp_path, seed=seed, budget=budget)
    res = run_goal(proj, "toy", Pipeline(toy_stages()), actor=AGENT, actor_type="agent", reserve=reserve)
    assert proj.executed_count("toy") == res["executed"] <= budget - reserve
    for r in proj.runs("toy")[:2] * 3:                                  # keep asking for runs past the budget
        try:
            rerun(proj, "toy", r["run_no"], Pipeline(toy_stages(high={"mesh": 2.0 + proj.executed_count("toy")})),
                  actor=AGENT, fidelity="high")
        except BudgetExhausted:
            pass
    assert proj.executed_count("toy") <= budget
    with pytest.raises(BudgetExhausted):
        while True:
            evaluate(proj, g, Pipeline(toy_stages(high={"mesh": 100.0 + proj.executed_count("toy")})),
                     {"x": 0.0, "y": 0.0}, "manual", "high", AGENT)
    assert proj.executed_count("toy") == budget


def test_database_refuses_an_executed_run_past_the_budget(tmp_path):
    proj, g = approved(tmp_path, budget=1)
    run_goal(proj, "toy", Pipeline(toy_stages()), actor=AGENT, actor_type="agent")
    rec = dict(proj.runs("toy")[0])
    with pytest.raises(Refused, match="budget exhausted"):
        proj.add_run(g, rec, AGENT)


def test_same_seed_gives_the_same_runs_and_another_seed_does_not(tmp_path):
    def signature(path, seed):
        proj, _ = approved(path, seed=seed, budget=9)
        run_goal(proj, "toy", Pipeline(toy_stages()), actor=AGENT, actor_type="agent")
        return [(r["phase"], r["design"], r["objective"], r["status"]) for r in proj.runs("toy")]
    a, b, c = signature(tmp_path / "a", 5), signature(tmp_path / "b", 5), signature(tmp_path / "c", 6)
    assert a == b and a != c


def test_cache_runs_are_free_and_reported(tmp_path):
    proj, g = approved(tmp_path, budget=10)
    CALLS["n"] = 0
    res = run_goal(proj, "toy", Pipeline(toy_stages()), actor=AGENT, actor_type="agent")
    assert res["cache_runs"] == 0 and CALLS["n"] == 2 * res["executed"]
    assert proj.plan_of("toy")["phases"][2]["runs"] == 0      # no high_fidelity: confirm would only repeat the cache
    first, calls = res["runs"][0], CALLS["n"]
    again = rerun(proj, "toy", first["run_no"], Pipeline(toy_stages()), actor=AGENT)
    assert not again["executed"] and again["cache_hits"] == ["bowl", "cost"]
    assert CALLS["n"] == calls and again["objective"] == first["objective"]      # a cached run called nothing
    assert proj.executed_count("toy") == res["executed"]
    # high fidelity changes bowl's resolved inputs, so bowl runs; its f is unchanged, so cost is still a cache hit
    r = rerun(proj, "toy", first["run_no"], Pipeline(toy_stages(high={"mesh": 4.0})), actor=AGENT, fidelity="high")
    assert r["executed"] and r["cache_hits"] == ["cost"]


def test_checks_and_constraints_decide_feasibility(tmp_path):
    proj, g = approved(tmp_path, budget=12, g_max=2.0)
    run_goal(proj, "toy", Pipeline(toy_stages(resid_limit=1e-3)), actor=AGENT, actor_type="agent")
    runs = proj.runs("toy")
    for r in runs:
        assert r["feasible"] == (r["status"] == "ok") == all(c["met"] for c in r["constraints"])
        if r["status"] == "infeasible":
            assert "violates bowl.g <= 2 m" in r["reason"] and "owner lead" in r["reason"]
    b = best(proj, "toy")
    assert b["status"] == "ok" and b["objective"] == min(r["objective"] for r in runs if r["status"] == "ok")
    proj2, _ = approved(tmp_path / "strict", budget=4)
    run_goal(proj2, "toy", Pipeline(toy_stages(resid_limit=1e-9)), actor=AGENT, actor_type="agent")
    assert {r["status"] for r in proj2.runs("toy")} == {"excluded"}
    assert "fails convergence check bowl.converged" in proj2.runs("toy")[0]["reason"]
    assert best(proj2, "toy") is None


# -- releases, stale, suspect ------------------------------------------------------------------------------------
def _ran(tmp_path, **kw):
    proj, g = approved(tmp_path, **kw)
    run_goal(proj, "toy", Pipeline(toy_stages()), actor=AGENT, actor_type="agent", reserve=2)
    return proj, g


def test_infeasible_or_excluded_runs_cannot_be_released_and_versions_must_increase(tmp_path):
    proj, g = _ran(tmp_path, budget=12, g_max=2.0)
    bad = next(r for r in proj.runs("toy") if r["status"] != "ok")
    with pytest.raises(Refused, match="only a feasible run"):
        release(proj, "part", "1.0.0", "toy", bad["run_no"], ["x", "y"], actor=HUMAN, actor_type="human", reason="r")
    b = best(proj, "toy")
    with pytest.raises(Refused, match="agent"):
        release(proj, "part", "1.0.0", "toy", b["run_no"], ["x", "y"], actor=AGENT, actor_type="agent", reason="r")
    with pytest.raises(Refused, match="include"):
        release(proj, "part", "1.0.0", "toy", b["run_no"], ["z"], actor=HUMAN, actor_type="human", reason="r")
    rel = release(proj, "part", "1.0.0", "toy", b["run_no"], ["x", "y", "offset"], actor=HUMAN, actor_type="human",
                  reason="best")
    assert rel["changes"] == ["first release"] and rel["design"]["offset"] == [0.5, "1"]
    for v in ("1.0.0", "0.9.9", "1.0"):
        with pytest.raises(Refused):
            release(proj, "part", v, "toy", b["run_no"], ["x", "y"], actor=HUMAN, actor_type="human", reason="r")
    other = next(r for r in proj.runs("toy") if r["status"] == "ok" and r["design"] != b["design"])
    rel2 = release(proj, "part", "1.1.0", "toy", other["run_no"], ["x", "y"], actor=HUMAN, actor_type="human",
                   reason="r")
    assert any(c.startswith("x: ") for c in rel2["changes"]) and "offset: removed" in rel2["changes"]
    assert [r["version"] for r in releases(proj, "part")] == ["1.0.0", "1.1.0"]


def test_agent_can_only_propose_a_release(tmp_path):
    proj, g = _ran(tmp_path, budget=8)
    b = best(proj, "toy")
    prop = propose_release(proj, "part", "1.0.0", "toy", b["run_no"], ["x", "y"], actor=AGENT, reason="best so far")
    assert prop["status"] == "proposed" and releases(proj) == []
    assert any(e["action"] == "loop.release.proposed" and e["actor"] == AGENT for e in ledger.events(db=proj.ledger_db))


def test_method_releases_stale_runs_and_rerun(tmp_path):
    src = tmp_path / "bowl_method.py"
    src.write_text("# bowl method, version 1\n")
    proj, g = approved(tmp_path / "p", budget=10)
    v1 = toy_stages(sources=[src])
    release_method(proj, v1[0], actor=HUMAN, actor_type="human", reason="first")
    with pytest.raises(Refused, match="agent"):
        release_method(proj, v1[1], actor=AGENT, actor_type="agent", reason="first")
    run_goal(proj, "toy", Pipeline(v1), actor=AGENT, actor_type="agent", reserve=2)
    assert stale(proj, proj.runs("toy")) == []
    with pytest.raises(Refused, match="same code"):
        release_method(proj, toy_stages(version="1.1.0", sources=[src])[0], actor=HUMAN, actor_type="human",
                       reason="nothing changed")
    src.write_text("# bowl method, version 2: finer mesh\n")
    with pytest.raises(Refused, match="give the changed code a new version"):
        check_methods(proj, toy_stages(sources=[src]))                 # changed code under a released number
    with pytest.raises(Refused, match="not greater"):
        release_method(proj, toy_stages(version="0.9.0", sources=[src])[0], actor=HUMAN, actor_type="human",
                       reason="r")
    v2 = toy_stages(version="1.1.0", sources=[src])
    release_method(proj, v2[0], actor=HUMAN, actor_type="human", reason="finer mesh")
    old = stale(proj, proj.runs("toy"))
    assert {e["run_no"] for e in old} == {r["run_no"] for r in proj.runs("toy")}
    assert old[0]["text"] == "newer method released: bowl 1.0.0 -> 1.1.0"
    b = best(proj, "toy")
    with pytest.raises(Refused, match="stale"):
        release(proj, "part", "1.0.0", "toy", b["run_no"], ["x", "y"], actor=HUMAN, actor_type="human", reason="r")
    assert best(proj, "toy", current_only=True) is None
    r = rerun(proj, "toy", b["run_no"], Pipeline(v2), actor=AGENT)
    assert r["stages"]["bowl"]["version"] == "1.1.0" and stale(proj, [r]) == []
    assert r["cache_hits"] == ["cost"]          # new bowl code runs; cost gets the same input and is reused
    assert best(proj, "toy", current_only=True)["run_no"] == r["run_no"]
    rel = release(proj, "part", "1.0.0", "toy", r["run_no"], ["x", "y"], actor=HUMAN, actor_type="human", reason="r")
    assert rel["changes"] == ["first release"]


def test_suspect_from_bad_fingerprints_and_from_an_experiments_issue_register(tmp_path):
    src = tmp_path / "engine.py"
    src.write_text("K = 1000  # wrong unit factor\n")
    proj, g = approved(tmp_path / "p", budget=6)
    run_goal(proj, "toy", Pipeline(toy_stages(sources=[src])), actor=AGENT, actor_type="agent")
    runs = proj.runs("toy")
    fp = runs[0]["stages"]["bowl"]["fingerprint"]
    sus = suspect(proj, runs, bad_fingerprints={fp})
    assert {e["run_no"] for e in sus} == {r["run_no"] for r in runs} and "defective" in sus[0]["text"]
    reg = [{"id": "EI-001", "title": "unit factor", "status": "open", "what": "K in g, not kg", "physics": "units",
            "effect": "f 1000x", "files": ["engine.py"], "found_by": {"experiment": "audit"},
            "bad_sha256": {"engine.py": issue_register.content_hashes(src)}}]
    path = issue_register.save(reg, tmp_path / "issues.json")
    for issues in (reg, path):
        hit = suspect(proj, runs, issues=issues)
        assert len(hit) == len(runs) and "suspect: computed with EI-001" in hit[0]["text"]
    assert suspect(proj, runs) == []
    b = best(proj, "toy")
    if b is not None:
        with pytest.raises(Refused, match="suspect"):
            release(proj, "part", "1.0.0", "toy", b["run_no"], ["x"], actor=HUMAN, actor_type="human", reason="r",
                    issues=reg)
        assert best(proj, "toy", current_only=True, issues=reg) is None


def test_run_and_release_tables_are_append_only(tmp_path):
    proj, g = _ran(tmp_path, budget=6)
    b = best(proj, "toy")
    release(proj, "part", "1.0.0", "toy", b["run_no"], ["x"], actor=HUMAN, actor_type="human", reason="r")
    release_method(proj, toy_stages()[1], actor=HUMAN, actor_type="human", reason="r")
    con = sqlite3.connect(proj.db)
    for sql in ("UPDATE runs SET status='ok'", "DELETE FROM runs", "UPDATE releases SET version='9.9.9'",
                "DELETE FROM releases", "UPDATE method_releases SET version='0.0.1'", "DELETE FROM method_releases"):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            con.execute(sql)
    con.close()
    shas = {e["detail"]["record_sha256"] for e in ledger.events(db=proj.ledger_db) if e["action"] == "loop.run"}
    assert shas == {r["sha256"] for r in proj.runs("toy")}            # every run is in the hash-chained ledger
    assert ledger.verify(db=proj.ledger_db)[0]


def test_report_contains_the_whole_story(tmp_path):
    proj, g = _ran(tmp_path, budget=10, g_max=2.0, kind="recommendation")
    b = best(proj, "toy")
    release(proj, "part", "1.0.0", "toy", b["run_no"], ["x", "y"], actor=HUMAN, actor_type="human", reason="r")
    proj.finish("toy", actor=AGENT, actor_type="agent", limits=["a toy bowl"])
    md = report(proj, "toy", bad_fingerprints={b["stages"]["bowl"]["fingerprint"]})
    for text in ("# Goal toy", "State: **done**", "| `bowl.g <= 2 m` | recommendation | lead |", "## Plan",
                 "| map |", "## Runs", "## Excluded and infeasible runs", "violates bowl.g <= 2 m",
                 f"Run {b['run_no']} ", "## Limits of the conclusion", "- a toy bowl", "part 1.0.0 from run",
                 "SUSPECT", "approved by lead"):
        assert text in md, text
