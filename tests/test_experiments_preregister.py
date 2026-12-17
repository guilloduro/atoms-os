"""Pre-registration: a plan written before the run is shown as such; an edited plan or a missing source is caught."""
import json
import os
import time

import pytest

from atoms_os.experiments import preregister as pr

F = [{"factor": "sheet_mm", "levels": [0.15, 0.5], "unit": "mm", "status": "OPENED", "source": "example stock sheet"}]


def _plan(tmp_path, **kw):
    args = dict(slug="t", question="q?", hypothesis="h", factors=F, outputs=["o.Q"], acceptance="error < 1e-6",
                out_dir=tmp_path / "r", log=tmp_path / "log.jsonl")
    args.update(kw)
    return pr.plan(**args)


def _later(p):
    os.utime(p, (time.time() + 2, time.time() + 2))


def test_registered_before_the_run(tmp_path):
    stamp = _plan(tmp_path)
    run = tmp_path / "r" / "trials.csv"
    run.write_text("status\nok\n")
    _later(run)
    c = pr.check(tmp_path / "r", [run], log=tmp_path / "log.jsonl")
    assert c["registered_before_run"] and c["plan_unchanged_since_logged"] and c["plan_sha256"] == stamp["sha256"]
    rows = (tmp_path / "r" / "factors.csv").read_text().splitlines()
    assert rows[0] == "factor,level,unit,status,source" and len(rows) == 3


def test_plan_edited_after_logging_is_caught(tmp_path):
    _plan(tmp_path)
    p = tmp_path / "r" / "PLAN.json"
    body = json.loads(p.read_text())
    body["hypothesis"] = "written after seeing the results"
    p.write_text(json.dumps(body))
    run = tmp_path / "r" / "trials.csv"
    run.write_text("x")
    _later(run)
    c = pr.check(tmp_path / "r", [run], log=tmp_path / "log.jsonl")
    assert not c["plan_unchanged_since_logged"] and not c["registered_before_run"]


def test_run_older_than_plan_is_not_before(tmp_path):
    run = tmp_path / "r" / "trials.csv"
    run.parent.mkdir(parents=True)
    run.write_text("x")
    os.utime(run, (time.time() - 100, time.time() - 100))
    _plan(tmp_path)
    assert not pr.check(tmp_path / "r", [run], log=tmp_path / "log.jsonl")["registered_before_run"]


def test_no_plan_file_says_so(tmp_path):
    assert pr.check(tmp_path, [], log=tmp_path / "log.jsonl") == {
        "registered": False, "note": "no PLAN.json: hypothesis not pre-registered"}


@pytest.mark.parametrize("bad", [{"source": ""}, {"status": "GUESS"}, {"levels": []}, {"unit": ""}])
def test_level_without_source_or_status_is_refused(tmp_path, bad):
    with pytest.raises(ValueError):
        _plan(tmp_path, factors=[{**F[0], **bad}])


def test_empty_hypothesis_is_refused(tmp_path):
    with pytest.raises(ValueError):
        _plan(tmp_path, hypothesis=" ")
