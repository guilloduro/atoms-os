"""CLI, MCP server and demo of atoms_os.loop. tmp_path only, synthetic data."""
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from atoms_os.loop import LoopProject, Pipeline, best, releases, run_goal
from atoms_os.loop import mcp_server
from atoms_os.loop.__main__ import main

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_loop import AGENT, HUMAN, approved, toy_goal, toy_stages  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def ran(tmp_path):
    proj, g = approved(tmp_path, budget=8)
    run_goal(proj, "toy", Pipeline(toy_stages()), actor=AGENT, actor_type="agent", reserve=1)
    return proj


def test_cli_read_commands(ran, capsys):
    p = str(ran.root)
    assert main(["status", "--project", p]) == 0
    executed = sum(r["executed"] for r in ran.runs("toy"))          # confirm re-runs are cache hits: free
    assert executed < 7 and f"toy: running, {executed}/8 runs executed" in capsys.readouterr().out
    assert main(["runs", "--project", p, "--goal", "toy"]) == 0
    assert len(capsys.readouterr().out.strip().splitlines()) == len(ran.runs("toy"))
    assert main(["best", "--project", p, "--goal", "toy"]) == 0
    assert f"run {best(ran, 'toy')['run_no']} " in capsys.readouterr().out
    assert main(["stale", "--project", p]) == 0
    assert "0 stale or suspect" in capsys.readouterr().out
    assert main(["report", "--project", p, "--goal", "toy"]) == 0
    assert "# Goal toy" in capsys.readouterr().out
    assert main(["runs", "--project", p]) == 2                            # needs --goal
    assert main(["status", "--project", str(ran.root / "nothing")]) == 2


def test_cli_release_is_for_human_approvers_only(ran, capsys):
    b = best(ran, "toy")
    args = ["release", "--project", str(ran.root), "--goal", "toy", "--run", str(b["run_no"]), "--artifact", "part",
            "--version", "1.0.0", "--include", "x,y", "--reason", "best"]
    assert main(args + ["--actor", AGENT, "--actor-type", "agent"]) == 1
    assert "refused" in capsys.readouterr().err
    assert main(args + ["--actor", HUMAN, "--actor-type", "human"]) == 0
    assert "released part 1.0.0" in capsys.readouterr().out
    assert [r["version"] for r in releases(ran)] == ["1.0.0"]


def talk(project, *requests):
    stdin = io.StringIO("".join(json.dumps(r) + "\n" for r in requests))
    stdout = io.StringIO()
    mcp_server.serve(project, stdin, stdout)
    return [json.loads(line) for line in stdout.getvalue().splitlines()]


def call(project, name, arguments=None):
    (resp,) = talk(project, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": name, "arguments": arguments or {}}})
    res = resp["result"]
    text = res["content"][0]["text"]
    return res["isError"], (text if res["isError"] else json.loads(text))


def test_mcp_agent_drafts_and_proposes_but_cannot_approve(tmp_path):
    proj = LoopProject(tmp_path, approvers=[HUMAN])
    (tools,) = talk(proj, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = [t["name"] for t in tools["result"]["tools"]]
    assert names == ["loop_status", "loop_runs", "loop_draft_goal", "loop_propose_release"]
    assert not any("approve" in n or n == "loop_release" for n in names)
    err, out = call(proj, "loop_draft_goal", {"goal": toy_goal().to_dict(), "actor": AGENT})
    assert not err and out["state"] == "draft"
    for name in ("loop_approve", "loop_approve_goal", "loop_release"):
        err, text = call(proj, name, {"goal": "toy"})
        assert err and "Unknown tool" in text
    assert proj.state("toy") == "draft"
    assert all(e["detail"]["actor_type"] == "agent" for e in proj.history("toy"))
    bad = toy_goal(name="ownerless").to_dict()
    bad["constraints"][0]["owner"] = ""
    err, text = call(proj, "loop_draft_goal", {"goal": bad, "actor": AGENT})
    assert err and "no owner" in text
    err, text = call(proj, "loop_draft_goal", {"goal": toy_goal(name="x").to_dict(), "actor": AGENT,
                                               "actor_type": "human"})
    assert err and "Unknown arguments" in text                          # an agent cannot declare itself human
    proj.approve("toy", actor=HUMAN, actor_type="human")
    run_goal(proj, "toy", Pipeline(toy_stages()), actor=AGENT, actor_type="agent")
    err, out = call(proj, "loop_status")
    assert not err and out["goals"][0]["state"] == "running"
    err, out = call(proj, "loop_runs", {"goal": "toy"})
    assert not err and len(out["runs"]) == len(proj.runs("toy"))
    b = best(proj, "toy")
    err, out = call(proj, "loop_propose_release", {"artifact": "part", "version": "1.0.0", "goal": "toy",
                                                   "run_no": b["run_no"], "include": ["x", "y"],
                                                   "reason": "best feasible", "actor": AGENT})
    assert not err and out["status"] == "proposed" and releases(proj) == []
    bad_run = next((r for r in proj.runs("toy") if r["status"] != "ok"), None)
    if bad_run:
        err, text = call(proj, "loop_propose_release", {"artifact": "part", "version": "1.0.0", "goal": "toy",
                                                        "run_no": bad_run["run_no"], "include": ["x"],
                                                        "reason": "r", "actor": AGENT})
        assert err and "only a feasible run" in text


def test_demo_runs_end_to_end_and_leaves_nothing_behind(tmp_path):
    before = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    out = subprocess.run([sys.executable, str(ROOT / "examples" / "loop" / "bracket" / "demo.py"), "--workdir",
                          str(tmp_path / "demo")], capture_output=True, text=True, env=env, timeout=300)
    assert out.returncode == 0, out.stderr
    text = out.stdout
    for expected in ("agent approves its own goal: REFUSED", "nothing runs before a human approves",
                     "plan: map 10, refine 10, confirm 3, reserve 1", "excluded: fails convergence check",
                     "soft_used_as_hard: modal.f1", "released bracket 1.0.0", "newer method released: beam_fe 1.0.0 -> 1.1.0",
                     "release of a stale run: REFUSED", "cache hits: geometry, modal", "released bracket 1.0.1",
                     "method beam_fe 1.0.0 -> 1.1.0", "goal done", "ledger verify: OK"):
        assert expected in text, expected
    assert (tmp_path / "demo" / "REPORT.md").is_file()
    after = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout
    assert after == before
