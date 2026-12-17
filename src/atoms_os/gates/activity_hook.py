"""Claude Code hook: a live, privacy-first activity feed of what an agent session is doing.

Register it (asynchronously, so it never slows the session) for PreToolUse, UserPromptSubmit, Stop, SubagentStart
and SubagentStop. It reads the hook JSON on stdin and appends one row to the ``activity`` table of the ledger
database. The table is append-only by trigger but not hash-chained: it is telemetry. Engineering facts belong in the
ledger's ``events`` table (see ``atoms_os.ledger``).

Privacy by design. A row holds: time, a short session id, the agent type, the hook event, the tool name and a one-line
description. The description is the agent's own one-line description of a shell command, a file name (last three path
parts), a search pattern, a web host or a tool name. It never holds the command text (which could contain a secret),
file contents, or the user's prompt.

Database: the one ledger path rule of atoms-os (``atoms_os.ledger.default_db``): ``ATOMS_LEDGER_DB``, else
``$CLAUDE_PROJECT_DIR/.atoms/ledger.sqlite``, else ``./.atoms/ledger.sqlite``. Times are written in UTC.

The hook must never disturb the session: every error is swallowed and the exit code is always 0.
"""
from __future__ import annotations

import datetime
import json
import sqlite3
import sys
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS activity(id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT NOT NULL, session TEXT, agent TEXT,
  event TEXT, tool TEXT, what TEXT);
CREATE TRIGGER IF NOT EXISTS activity_no_update BEFORE UPDATE ON activity BEGIN SELECT RAISE(ABORT, 'append-only'); END;
CREATE TRIGGER IF NOT EXISTS activity_no_delete BEFORE DELETE ON activity BEGIN SELECT RAISE(ABORT, 'append-only'); END;
"""


def ledger_path() -> Path:
    """Where hooks find the ledger: ``atoms_os.ledger.default_db()``. Imported lazily (inside the hook's error
    handling), with ``src/`` put on the path when the hook runs as a plain script from a clone."""
    try:
        from atoms_os import ledger
    except ImportError:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from atoms_os import ledger
    return ledger.default_db()


def short_path(p) -> str:
    parts = Path(str(p)).parts
    return "/".join(parts[-3:]) if parts else ""


def describe(h: dict) -> str:
    """One readable line for a hook event, built only from non-sensitive fields."""
    ev, tool, ti = h.get("hook_event_name", ""), h.get("tool_name", "") or "", h.get("tool_input") or {}
    if ev == "UserPromptSubmit":
        return "new user prompt"
    if ev == "Stop":
        return "finished the turn, waiting"
    if ev in ("SubagentStart", "SubagentStop"):
        return f"{'started' if ev == 'SubagentStart' else 'finished'} subagent {h.get('agent_type') or ''}".strip()
    if tool in ("Bash", "PowerShell"):
        return ti.get("description") or f"{tool} command (no description)"
    if tool in ("Edit", "Write", "Read", "NotebookEdit"):
        verb = {"Edit": "editing", "Write": "writing", "Read": "reading", "NotebookEdit": "editing"}[tool]
        return verb + " " + short_path(ti.get("file_path", "") or ti.get("notebook_path", ""))
    if tool in ("Grep", "Glob"):
        return f"searching files for {str(ti.get('pattern', ''))[:60]}"
    if tool == "WebFetch":
        url = str(ti.get("url", ""))
        return "reading web page " + (url.split("/")[2] if "//" in url else url)[:80]
    if tool == "WebSearch":
        return "searching the web"
    if tool in ("Agent", "Task"):
        return f"delegating: {ti.get('description', '')}"[:120]
    if tool == "Skill":
        return f"loading skill {ti.get('skill', '')}"
    if tool.startswith("mcp__"):
        return "using " + tool.split("__")[-1].replace("_", " ")
    return tool


def record(h: dict, db=None, now: datetime.datetime | None = None) -> None:
    now = now or datetime.datetime.now(datetime.timezone.utc)
    row = (now.isoformat(timespec="seconds"), str(h.get("session_id", ""))[:8], h.get("agent_type") or "main",
           h.get("hook_event_name", ""), h.get("tool_name", ""), describe(h)[:200])
    path = Path(db) if db else ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=5)
    try:
        con.executescript(SCHEMA)
        con.execute("INSERT INTO activity (time, session, agent, event, tool, what) VALUES (?,?,?,?,?,?)", row)
        con.commit()
    finally:
        con.close()


def main() -> None:
    try:
        h = json.loads(sys.stdin.read() or "{}")
        if isinstance(h, dict):
            record(h)
    except Exception:
        pass
    sys.exit(0)


if __name__ == "__main__":
    main()
