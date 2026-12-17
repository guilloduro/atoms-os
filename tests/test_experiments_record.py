"""plan() and record(): the lifecycle rules, enforced on a throwaway git project with a synthetic engine."""
import hashlib
import json
import sqlite3

import pytest

from atoms_os.experiments import Archive, experiment, plan, record, validate
from experiments_helpers import age, done_card, drop, git, make_project, needs_git, plan_card, run_now

pytestmark = needs_git


@pytest.fixture
def env(tmp_path):
    proj, pkg, model = make_project(tmp_path)
    yield proj, pkg, model
    drop(pkg, proj.root)


def _rows(proj, slug):
    con = sqlite3.connect(proj.db)
    try:
        return con.execute("SELECT outcome, imported_at, supersedes, id FROM records WHERE origin=? "
                           "ORDER BY imported_at, rowid", ("experiment/" + slug,)).fetchall()
    finally:
        con.close()


def test_plan_then_record_keeps_the_expectation_written_first(env):
    proj, pkg, _ = env
    pid = plan(plan_card(pkg), proj)
    assert (proj.experiments / "toy-double" / "PLAN.md").is_file()
    run_now(proj)
    rid, folder = record(done_card(pkg), project=proj)
    rows = _rows(proj, "toy-double")
    assert [r[0] for r in rows] == ["planned", "held"]
    assert rows[1][2] == pid and rows[0][1] <= rows[1][1]
    md = (folder / "EXPERIMENT.md").read_text(encoding="utf-8")
    order = ["# Doubling check", "| attribute | value |", "## Answer", "## Question", "## Why, and who asked",
             "## Expected", "## Method (how)", "## Using", "## Setup", "## Runs", "## Results",
             "## Hypotheses: held or failed", "## Conclusion", "## Limitations", "## Checks", "## Next", "## Provenance"]
    pos = [md.index(h) for h in order]
    assert pos == sorted(pos)
    assert "Written before the run: plan record" in md
    with Archive(proj.db) as arc:
        assert [r[0] for r in arc.db.execute("SELECT id FROM latest_records")] == [rid]
        roles = {r[0] for r in arc.db.execute("SELECT role FROM record_artifacts WHERE record_id=?", (rid,))}
        assert roles == {"report", "card", "run"}
        assert tuple(arc.db.execute("SELECT value, unit FROM metrics WHERE record_id=?", (rid,)).fetchone()) == (2.0, "1")


def test_provenance_is_stamped_from_git_and_sys_modules(env):
    proj, pkg, _ = env
    plan(plan_card(pkg), proj)
    _, folder = record(done_card(pkg), project=proj)
    saved = json.loads((folder / "experiment.json").read_text(encoding="utf-8"))
    prov, card = saved["provenance"], saved["card"]
    head = git(proj.root, "rev-parse", "HEAD")
    assert prov["engine_commit"] == head and prov["engine_dirty_files"] == []
    model = f"{pkg}/model.py"
    assert prov["file_sha256"][model] == hashlib.sha256((proj.root / model).read_bytes()).hexdigest()
    assert f"{pkg}/__init__.py" in card["using"], "imported engine files are added even when not typed"
    assert card["using_typed"] == [model]
    assert prov["loaded_files"][model]["state"] == "committed" and len(prov["loaded_files"][model]["git_blob"]) == 40
    assert prov["engine_issues"] == []


def test_engine_packages_are_configurable(tmp_path):
    proj, pkg, _ = make_project(tmp_path, engine=("some_other_pkg",))
    try:
        assert experiment.loaded_files(proj.root, ("some_other_pkg",)) == []
        assert f"{pkg}/model.py" in experiment.loaded_files(proj.root, (pkg,))
        assert f"{pkg}/model.py" in experiment.loaded_files(proj.root, ())       # () = everything under root
    finally:
        drop(pkg, proj.root)


def test_an_unplanned_experiment_is_refused(env):
    proj, pkg, _ = env
    with pytest.raises(ValueError, match="plan the experiment first"):
        record(done_card(pkg, slug="never-planned"), project=proj)


def test_exploratory_runs_say_so(env):
    proj, pkg, _ = env
    hy = [{"id": "H1", "text": "none: exploratory", "decided_by": "nothing yet", "verdict": "open"}]
    rid, folder = record(done_card(pkg, slug="first-look", exploratory="first look at a new block", hypotheses=hy,
                                   outcome="exploratory"), project=proj)
    assert "Not planned: exploratory run. Reason: first look" in (folder / "EXPERIMENT.md").read_text(encoding="utf-8")


def test_a_changed_hypothesis_needs_a_reason(env):
    proj, pkg, _ = env
    plan(plan_card(pkg), proj)
    with pytest.raises(ValueError, match="hypothesis_changed"):
        record(done_card(pkg, hypothesis="something else"), project=proj)
    changed = [{"id": "H1", "text": "rewritten after the run", "decided_by": "o.y", "verdict": "held"}]
    with pytest.raises(ValueError, match="hypothesis_changed"):
        record(done_card(pkg, hypotheses=changed), project=proj)
    _, folder = record(done_card(pkg, hypothesis="something else", hypothesis_changed="the first run showed X"),
                       project=proj)
    assert "Changed because: the first run showed X" in (folder / "EXPERIMENT.md").read_text(encoding="utf-8")


def test_results_need_a_number_a_unit_and_their_run(env):
    proj, pkg, _ = env
    r = {"name": "y", "value": 2.0, "unit": "1", "conditions": "-", "run": "r1"}
    for bad, msg in (({**r, "unit": ""}, "no unit"), ({**r, "value": "high"}, "number"),
                     ({**r, "run": "typed-by-hand"}, "not in runs"), ({k: v for k, v in r.items() if k != "unit"},
                                                                      "needs name, value, unit")):
        with pytest.raises(ValueError, match=msg):
            validate(done_card(pkg, results=[bad]), proj)


def test_incomplete_cards_and_missing_files_are_refused(env):
    proj, pkg, _ = env
    for k in proj.required:
        with pytest.raises(ValueError):
            validate(done_card(pkg, **{k: ""}), proj)
    with pytest.raises(ValueError, match="run file does not exist"):
        validate(done_card(pkg, runs=[{"name": "r1", "file": "runs/missing.json"}]), proj)
    with pytest.raises(ValueError, match="does not exist"):
        validate(done_card(pkg, using=["no/such.py"]), proj)
    with pytest.raises(ValueError, match="review"):
        validate(done_card(pkg, status="reviewed"), proj)


def test_modified_or_untracked_code_is_refused(env):
    proj, pkg, _ = env
    plan(plan_card(pkg), proj)
    (proj.root / pkg / "model.py").write_text("def double(x):\n    return x + x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="modified or untracked"):
        record(done_card(pkg), project=proj)
    (proj.root / pkg / "extra.py").write_text("X = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="untracked"):
        record(done_card(pkg, using=[f"{pkg}/extra.py"]), project=proj)


def test_no_git_checkout_is_refused(tmp_path):
    from atoms_os.experiments import project
    root = tmp_path / "plain"
    (root / "runs").mkdir(parents=True)
    (root / "m.py").write_text("X = 1\n")
    (root / "runs" / "r1.json").write_text("{}")
    proj = project(root=root, require_attributes=False)
    card = {**done_card("x", using=["m.py"], exploratory="no plan"), "hypotheses": None, "kind": None}
    with pytest.raises(ValueError, match="no engine commit"):
        record(card, project=proj)


def test_plan_needs_question_why_hypotheses_and_open_verdicts(env):
    proj, pkg, _ = env
    for k in ("question", "why", "hypothesis", "asked_by", "method"):
        with pytest.raises(ValueError, match="before anything runs"):
            plan(plan_card(pkg, **{k: ""}), proj)
    with pytest.raises(ValueError, match="hypotheses missing"):
        plan(plan_card(pkg, hypotheses=[]), proj)
    with pytest.raises(ValueError, match="decided_by"):
        plan(plan_card(pkg, hypotheses=[{"id": "H1", "text": "t", "verdict": "open"}]), proj)
    with pytest.raises(ValueError, match="verdict"):
        plan(plan_card(pkg, hypotheses=[{"id": "H1", "text": "t", "decided_by": "n", "verdict": "held"}]), proj)
    with pytest.raises(ValueError, match="kind must be"):
        plan(plan_card(pkg, kind="vibes"), proj)
    with pytest.raises(ValueError, match="requirements"):
        plan(plan_card(pkg, requirements=["R7"]), proj)


def test_id_patterns_are_configurable(tmp_path):
    from atoms_os.experiments import project
    proj0, pkg, _ = make_project(tmp_path)
    try:
        proj = project(root=proj0.root, engine=(pkg,), id_patterns={"requirements": r"^PRJ-\d+$"})
        plan(plan_card(pkg, requirements=["PRJ-12"]), proj)
        with pytest.raises(ValueError, match="PRJ"):
            plan(plan_card(pkg, slug="other", requirements=["REQ-001"]), proj)
    finally:
        drop(pkg, proj0.root)


def test_outcome_follows_the_verdicts_and_answer_is_required(env):
    proj, pkg, _ = env
    plan(plan_card(pkg), proj)
    with pytest.raises(ValueError, match="verdicts give"):
        record(done_card(pkg, outcome="failed"), project=proj)
    open_h = [{"id": "H1", "text": "y = 2 at x = 1", "decided_by": "o.y of run r1 equals 2", "verdict": "open"}]
    with pytest.raises(ValueError, match="verdict"):
        record(done_card(pkg, hypotheses=open_h), project=proj)
    with pytest.raises(ValueError, match="answer"):
        record(done_card(pkg, answer=""), project=proj)
    assert experiment.derive_outcome([{"verdict": "held"}, {"verdict": "failed"}]) == "partly"
    assert experiment.derive_outcome([{"verdict": "failed"}]) == "failed"
    assert experiment.derive_outcome([{"verdict": "held"}, {"verdict": "open"}]) == "open"


def test_a_plan_can_name_a_script_still_to_be_written(env):
    proj, pkg, _ = env
    plan(plan_card(pkg, using=[f"{pkg}/model.py", "studies/not_written_yet.py"]), proj)
    assert "`studies/not_written_yet.py` (to be written)" in (proj.experiments / "toy-double" / "PLAN.md").read_text(
        encoding="utf-8")
    with pytest.raises(ValueError, match="does not exist"):
        record(done_card(pkg, using=[f"{pkg}/model.py", "studies/not_written_yet.py"]), project=proj)


def test_a_preregistered_plan_counts_and_a_rewritten_one_is_refused(env):
    proj, pkg, _ = env
    from atoms_os.experiments import preregister
    preregister.plan("pre-x", question="q", hypothesis="y equals 2 x", factors=[], outputs=["o.y"], acceptance="y=2",
                     out_dir=proj.home / "prereg" / "pre-x", log=proj.prereg_log)
    card = done_card(pkg, slug="pre-x", hypothesis="y equals 2 x")
    _, folder = record(card, project=proj)
    assert "pre-registered" in (folder / "EXPERIMENT.md").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="differs from a pre-registered one"):
        record(done_card(pkg, slug="pre-x", hypothesis="something else"), project=proj)
    planf = proj.home / "prereg" / "pre-x" / "PLAN.json"
    planf.write_text(json.dumps({"slug": "pre-x", "hypothesis": "edited after the run"}), encoding="utf-8")
    with pytest.raises(ValueError, match="changed after it was logged"):
        record(card, project=proj)


def test_a_rerun_supersedes_and_the_old_result_stays(env):
    proj, pkg, _ = env
    plan(plan_card(pkg), proj)
    rid1, _ = record(done_card(pkg), project=proj)
    rid2, _ = record(done_card(pkg, conclusion="it doubles, v2"), project=proj)
    rows = _rows(proj, "toy-double")
    assert len(rows) == 3 and rows[2][2] == rid1 and rows[2][3] == rid2


def test_figures_are_copied_next_to_the_report_and_tools_are_stored(env):
    proj, pkg, _ = env
    png = proj.root / "fig.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
    deck = proj.root / "solver.inp"
    deck.write_text("*example input deck\n")
    plan(plan_card(pkg), proj)
    rid, folder = record(done_card(pkg, tools=[{"name": "ExampleSolver", "version": "1.0", "files": ["solver.inp"]}]),
                         artifacts=[("figure", png)], project=proj)
    md = (folder / "EXPERIMENT.md").read_text(encoding="utf-8")
    assert "![fig.png](fig.png)" in md and (folder / "fig.png").read_bytes() == png.read_bytes()
    with Archive(proj.db) as arc:
        roles = {r[0] for r in arc.db.execute("SELECT role FROM record_artifacts WHERE record_id=?", (rid,))}
    assert {"figure", "tool-input"} <= roles
    with pytest.raises(ValueError, match="needs name, version, files"):
        record(done_card(pkg, tools=[{"name": "X"}]), project=proj)


# ---------------------------------------------------------------- review finding 2: re-planning must not hide a change
def test_replanning_with_a_new_hypothesis_still_needs_a_reason(env):
    proj, pkg, _ = env
    plan(plan_card(pkg, hypothesis="y equals 3 x"), proj)          # the original expectation
    plan(plan_card(pkg, hypothesis="y equals 2 x"), proj)          # re-planned to fit the result
    run_now(proj)
    with pytest.raises(ValueError, match="hypothesis_changed"):
        record(done_card(pkg, hypothesis="y equals 2 x"), project=proj)
    _, folder = record(done_card(pkg, hypothesis="y equals 2 x", hypothesis_changed="the plan had a typo"),
                       project=proj)
    md = (folder / "EXPERIMENT.md").read_text(encoding="utf-8")
    assert 'The first plan expected: "y equals 3 x"' in md and "Changed because: the plan had a typo" in md


def test_replanning_the_hypothesis_list_still_needs_a_reason(env):
    proj, pkg, _ = env
    plan(plan_card(pkg), proj)
    h = [{"id": "H1", "text": "y = 3 at x = 1", "decided_by": "o.y", "verdict": "open"}]
    plan(plan_card(pkg, hypotheses=h), proj)
    run_now(proj)
    with pytest.raises(ValueError, match="hypothesis_changed"):
        record(done_card(pkg, hypotheses=[{**h[0], "verdict": "failed"}]), project=proj)


def test_a_reregistered_hypothesis_still_needs_a_reason(env):
    proj, pkg, _ = env
    from atoms_os.experiments import preregister
    kw = dict(question="q", factors=[], outputs=["o.y"], acceptance="y=2", out_dir=proj.home / "prereg" / "pre-y",
              log=proj.prereg_log)
    preregister.plan("pre-y", hypothesis="y equals 3 x", **kw)
    preregister.plan("pre-y", hypothesis="y equals 2 x", **kw)       # PLAN.json overwritten with the new text
    run_now(proj)
    with pytest.raises(ValueError, match="hypothesis_changed"):
        record(done_card(pkg, slug="pre-y", hypothesis="y equals 2 x"), project=proj)
    _, folder = record(done_card(pkg, slug="pre-y", hypothesis="y equals 2 x", hypothesis_changed="typo"),
                       project=proj)
    assert "first registered: \"y equals 3 x\"" in (folder / "EXPERIMENT.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- review finding 8: the plan must predate the run
def test_written_before_the_run_only_when_the_run_files_are_newer_than_the_plan(env):
    proj, pkg, _ = env
    age(proj.root / "runs" / "r1.json", 600)                     # the run happened ten minutes ago
    plan(plan_card(pkg), proj)                                   # the plan is written now, after it
    _, folder = record(done_card(pkg), project=proj)
    md = (folder / "EXPERIMENT.md").read_text(encoding="utf-8")
    assert "Written before the run" not in md
    assert "Planned AFTER the run" in md and "runs/r1.json" in md
    saved = json.loads((folder / "experiment.json").read_text(encoding="utf-8"))["card"]["planning"]
    assert saved["before_run"] is False and saved["first_run_file"] == "runs/r1.json"
    run_now(proj)                                                # re-run after the plan
    _, folder = record(done_card(pkg, conclusion="re-run"), project=proj)
    md = (folder / "EXPERIMENT.md").read_text(encoding="utf-8")
    assert "Written before the run: plan record" in md
    assert json.loads((folder / "experiment.json").read_text(encoding="utf-8"))["card"]["planning"]["before_run"]


def test_a_preregistration_after_the_run_is_not_called_before_it(env):
    proj, pkg, _ = env
    from atoms_os.experiments import preregister
    age(proj.root / "runs" / "r1.json", 600)
    preregister.plan("pre-z", question="q", hypothesis="y equals 2 x", factors=[], outputs=["o.y"], acceptance="y=2",
                     out_dir=proj.home / "prereg" / "pre-z", log=proj.prereg_log)
    _, folder = record(done_card(pkg, slug="pre-z", hypothesis="y equals 2 x"), project=proj)
    md = (folder / "EXPERIMENT.md").read_text(encoding="utf-8")
    assert "Written before the run" not in md and "Pre-registered AFTER the run" in md


# --- regression: a pre-registered hypothesis cannot be "kept" by quoting it inside a different one ---

def test_a_card_that_only_contains_the_registered_hypothesis_needs_a_reason(tmp_path):
    from atoms_os.experiments import preregister
    proj, pkg, _ = make_project(tmp_path)
    try:
        kw = dict(question="q", factors=[], outputs=["o.y"], acceptance="y=2",
                  out_dir=proj.home / "prereg" / "pre-y", log=proj.prereg_log)
        preregister.plan("pre-y", hypothesis="y equals 3 x", **kw)
        preregister.plan("pre-y", hypothesis="y equals 2 x", **kw)
        run_now(proj)
        with pytest.raises(ValueError, match="differs from a pre-registered one"):
            record(done_card(pkg, slug="pre-y", hypothesis="not y equals 3 x; y equals 2 x"), project=proj)
    finally:
        drop(pkg, proj.root)
