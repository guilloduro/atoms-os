"""Gates demo: feed synthetic Claude Code hook events to the hooks, exactly as Claude Code would (JSON on stdin),
in a temporary folder, and print what each hook answers.

    python examples/gates/demo.py

Shows: the prompt gate injecting the rules block, the activity hook recording a privacy-safe line, the subagent
gate allowing starts up to the limit (here 2) and then denying, and the same cap holding on first use, before any
ledger exists, for both gated tool names (``Agent`` and ``Task``).
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

GATES = Path(__file__).resolve().parents[2] / "src" / "atoms_os" / "gates"


def hook(script, payload, env):
    p = subprocess.run([sys.executable, str(GATES / script)], input=json.dumps(payload), capture_output=True,
                       text=True, env=env)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def main():
    work = Path(tempfile.mkdtemp(prefix="atoms-gates-demo-"))
    env = {k: v for k, v in os.environ.items() if not k.startswith("ATOMS_")}
    env.update(ATOMS_LEDGER_DB=str(work / "ledger.sqlite"), ATOMS_GATE_CLAIMS_DB=str(work / "claims.sqlite"),
               ATOMS_MAX_SUBAGENTS="2")
    try:
        code, out, _ = hook("prompt_gate.py", {"hook_event_name": "UserPromptSubmit", "prompt": "Add a stiffener rib."}, env)
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        print(f"prompt_gate (exit {code}) injects {len(ctx)} chars, first line:\n  {ctx.splitlines()[0][:110]}...")

        session = {"session_id": "demo0001-session", "hook_event_name": "PreToolUse"}
        hook("activity_hook.py", {**session, "tool_name": "Bash",
                                  "tool_input": {"command": "make test TOKEN=example-secret", "description": "Run the unit tests"}}, env)
        con = sqlite3.connect(work / "ledger.sqlite")
        print("activity_hook recorded:", con.execute("SELECT event, tool, what FROM activity").fetchall())
        con.close()

        for i in range(3):
            code, out, err = hook("subagent_gate.py", {**session, "tool_name": "Agent", "tool_input": {"description": f"task {i}"}}, env)
            decision = json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "allow"
            print(f"subagent_gate start #{i + 1}: {decision} (exit {code})")

        fresh = dict(env, ATOMS_LEDGER_DB=str(work / "fresh" / "ledger.sqlite"),
                     ATOMS_GATE_CLAIMS_DB=str(work / "fresh" / "claims.sqlite"), ATOMS_MAX_SUBAGENTS="1")
        for i, tool in enumerate(("Agent", "Task")):
            code, out, err = hook("subagent_gate.py", {**session, "tool_name": tool, "tool_input": {}}, fresh)
            decision = json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "allow"
            print(f"subagent_gate on a fresh setup, limit 1, {tool} start #{i + 1}: {decision} (exit {code})")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
