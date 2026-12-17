"""Loop MCP server (stdio, JSON-RPC 2.0, one message per line), the agent's door to a loop project.

Through it an agent can read goals and runs, draft a goal and propose a release. It cannot approve a goal, release
a design or release a method: there is no tool for it, and every action taken through this server is recorded with
``actor_type = "agent"`` whatever the client claims. Approvals stay with a declared human, in Python or the CLI.

Tools:
  loop_status           goals, their state and run counts
  loop_runs             the runs of one goal (design, objective, status, reason, methods)
  loop_draft_goal       draft a goal from a JSON object (Goal fields); the owner-and-reason rule applies
  loop_propose_release  run every release check and write a proposal to the ledger; makes no release

Run:
  python -m atoms_os.loop.mcp_server --project <folder>      (or set ATOMS_PROJECT; default: current folder)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import TextIO

from .goal import Goal
from .releases import propose_release
from .store import LoopProject

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_LINE = 1_000_000
ACTOR_TYPE = "agent"     # everything through this door is an agent action

_ACTOR = {"type": "string", "maxLength": 128}
TOOLS = [
    {"name": "loop_status", "description": "Goals of the loop project with their state and run counts.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "loop_runs", "description": "The runs of one goal: design, objective, status and the reason.",
     "inputSchema": {"type": "object", "required": ["goal"], "additionalProperties": False,
                     "properties": {"goal": {"type": "string"}}}},
    {"name": "loop_draft_goal",
     "description": "Draft a goal (objective, constraints with owner, reason, source and kind, design inputs, "
                    "fixed inputs, budget). A person must approve it before anything runs.",
     "inputSchema": {"type": "object", "required": ["goal", "actor"], "additionalProperties": False,
                     "properties": {"goal": {"type": "object"}, "actor": _ACTOR}}},
    {"name": "loop_propose_release",
     "description": "Propose releasing a feasible run as a version of an artifact. Runs every release check and "
                    "records the proposal; a person makes the release.",
     "inputSchema": {"type": "object", "additionalProperties": False,
                     "required": ["artifact", "version", "goal", "run_no", "include", "reason", "actor"],
                     "properties": {"artifact": {"type": "string"}, "version": {"type": "string"},
                                    "goal": {"type": "string"}, "run_no": {"type": "integer"},
                                    "include": {"type": "array", "items": {"type": "string"}},
                                    "reason": {"type": "string"}, "actor": _ACTOR}}},
]


def _actor(args: dict) -> str:
    a = args.get("actor")
    if not isinstance(a, str) or not a.strip() or len(a) > 128:
        raise ValueError("actor must name the agent (1-128 characters)")
    return a.strip()


def run_tool(project: LoopProject, name: str, args: dict) -> dict:
    allowed = {t["name"]: set(t["inputSchema"]["properties"]) for t in TOOLS}
    if name not in allowed:
        raise ValueError(f"Unknown tool: {name}")
    unknown = set(args) - allowed[name]
    if unknown:
        raise ValueError(f"Unknown arguments: {sorted(unknown)}")
    if name == "loop_status":
        out = []
        for g in project.goals():
            runs = project.runs(g)
            out.append({"goal": g, "state": project.state(g), "budget": project.goal(g).budget,
                        "executed": sum(r["executed"] for r in runs), "feasible": sum(r["status"] == "ok" for r in runs)})
        return {"goals": out, "approvers": project.approvers}
    if name == "loop_runs":
        return {"runs": [{"run_no": r["run_no"], "phase": r["phase"], "fidelity": r["fidelity"],
                          "design": r["design"], "objective": r.get("objective"), "status": r["status"],
                          "reason": r["reason"], "cache_hits": r["cache_hits"],
                          "methods": {s: f"{v['method']} {v['version']}" for s, v in r["stages"].items()}}
                         for r in project.runs(args["goal"])]}
    if name == "loop_draft_goal":
        if not isinstance(args.get("goal"), dict):
            raise ValueError("goal must be an object")
        g = Goal.from_dict(args["goal"])
        digest = project.draft(g, actor=_actor(args), actor_type=ACTOR_TYPE)
        return {"goal": g.name, "state": project.state(g.name), "goal_sha256": digest,
                "next": "a declared human approver must approve it before anything runs"}
    rn = args.get("run_no")
    if isinstance(rn, bool) or not isinstance(rn, int):
        raise ValueError("run_no must be an integer")
    inc = args.get("include")
    if not isinstance(inc, list) or not all(isinstance(x, str) for x in inc):
        raise ValueError("include must be a list of input names")
    for k in ("artifact", "version", "goal", "reason"):
        if not isinstance(args.get(k), str):
            raise ValueError(f"{k} must be a string")
    return propose_release(project, args["artifact"], args["version"], args["goal"], rn, args["include"],
                           actor=_actor(args), reason=args["reason"])


def handle(project: LoopProject, request: dict) -> dict | None:
    """Answer one JSON-RPC request. Returns None for notifications (no id)."""
    ident = request.get("id")
    if ident is None:
        return None
    method = request.get("method")
    params = request.get("params") or {}
    if method == "initialize":
        import atoms_os
        asked = params.get("protocolVersion")
        result = {"protocolVersion": asked if asked in SUPPORTED_VERSIONS else PROTOCOL_VERSION,
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "atoms-os-loop", "version": atoms_os.__version__}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        try:
            text = json.dumps(run_tool(project, params["name"], params.get("arguments") or {}), ensure_ascii=False)
            result = {"content": [{"type": "text", "text": text}], "isError": False}
        except Exception as error:   # tool errors are reported to the agent, not raised
            result = {"content": [{"type": "text", "text": str(error)}], "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def serve(project: LoopProject, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> None:
    for line in stdin:
        if not line.strip() or len(line) > MAX_LINE:
            continue
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError("request must be a JSON object")
        except ValueError as error:
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(error)}}
        else:
            response = handle(project, request)
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atoms_os.loop.mcp_server")
    ap.add_argument("--project", default=os.environ.get("ATOMS_PROJECT", "."),
                    help="project folder (default: $ATOMS_PROJECT or the current folder)")
    a = ap.parse_args(argv)
    serve(LoopProject(Path(a.project).resolve()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
