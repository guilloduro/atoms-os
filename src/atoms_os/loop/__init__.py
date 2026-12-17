"""The engineering loop: a goal, a pipeline of versioned analysis stages, a budgeted search, physical checks on
every run, releases of the best feasible design, and stale or suspect flags when a method changes.

    from atoms_os.loop import (Check, Constraint, DesignInput, Goal, LoopProject, Pipeline, Stage, Var, Wire,
                               release, release_method, run_goal, stale)

    proj = LoopProject("my-project", approvers=["lead-engineer"])
    proj.draft(goal, actor="sizing-agent", actor_type="agent")
    proj.approve(goal.name, actor="lead-engineer", actor_type="human")
    run_goal(proj, goal.name, pipeline, actor="sizing-agent", actor_type="agent")

Command line: ``python -m atoms_os.loop status|runs|best|release|stale|report --project DIR``.
MCP server:   ``python -m atoms_os.loop.mcp_server --project DIR`` (agents draft goals and propose releases;
they cannot approve either).
"""
from .checks import Check
from .goal import Constraint, DesignInput, Goal
from .releases import (check_methods, judge_runs, latest_method, method_releases, propose_release, release,
                       release_method, releases, stale, suspect)
from .report import report
from .search import BudgetExhausted, best, evaluate, latin_hypercube, plan, rerun, run_goal
from .stages import Pipeline, Refused, Stage, Var, Wire, parse_version
from .store import LoopProject

__all__ = ["BudgetExhausted", "Check", "Constraint", "DesignInput", "Goal", "LoopProject", "Pipeline", "Refused",
           "Stage", "Var", "Wire", "best", "check_methods", "evaluate", "judge_runs", "latest_method",
           "latin_hypercube",
           "method_releases", "parse_version", "plan", "propose_release", "release", "release_method", "releases",
           "report", "rerun", "run_goal", "stale", "suspect"]
