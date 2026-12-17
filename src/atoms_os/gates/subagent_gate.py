"""PreToolUse gate: at most N subagents running at the same time, over all sessions on this machine.

Why: parallel subagents are cheap to start and expensive to run. Without a hard cap a single turn can start many of
them at once, stall the machine and burn through a usage budget. A sentence in an instructions file does not stop
that; a hook that answers "deny" does.

Register it as a synchronous PreToolUse hook with matcher ``Agent|Task``. It reads the hook JSON on stdin and counts
what is running from the ``activity`` table that ``activity_hook`` fills. The gated tool names come from
``ATOMS_GATED_TOOLS`` (comma-separated, default ``Agent,Task``); any other tool passes without a check.

The activity table is read read-only. On first use, when the ledger file or its activity table does not exist yet,
the gate creates the empty table (same schema as ``activity_hook``), which means zero subagents running, and goes on
to enforce the cap with its claims. It never writes rows to the ledger.

  running subagent  a SubagentStart with no later SubagentStop for the same session and agent type, inside the burst
                    of activity that reaches the present (no silence longer than STALE_MINUTES inside it). A start
                    from before a longer silence belongs to an agent that was killed and is ignored.
  claim             the activity feed shows a new subagent only seconds after it was approved (the telemetry hook runs
                    asynchronously), so several starts in one turn would all pass the check. Every approved start is
                    therefore written to a small claims table inside the same ``BEGIN IMMEDIATE`` transaction as the
                    check. A claim counts for CLAIM_SECONDS, or until the feed shows the matching SubagentStart.

Decision: deny when running subagents + pending claims >= the limit. The limit is ``ATOMS_MAX_SUBAGENTS`` (default 4).

Output: a deny prints ``hookSpecificOutput.permissionDecision = "deny"`` with a reason and exits 0. An internal error
prints a message on stderr and exits 1, which Claude Code treats as a non-blocking error: the call goes through and
the message is shown, so the gate fails open but never silently.

Limits: it only sees sessions that run ``activity_hook``; it cannot see other tools or sessions started elsewhere.
Times are written in UTC.

Files: the ledger from ``atoms_os.ledger.default_db()`` (``ATOMS_LEDGER_DB``, else
``$CLAUDE_PROJECT_DIR/.atoms/ledger.sqlite``, else ``./.atoms/ledger.sqlite``) and ``ATOMS_GATE_CLAIMS_DB`` (else
``gate_claims.sqlite`` next to the ledger).
"""
from __future__ import annotations

import datetime
import json
import os
import sqlite3
import sys
from pathlib import Path

try:
    from atoms_os import ledger as _ledger
    from atoms_os.gates import activity_hook
except ImportError:  # run as a plain script from a clone: put src/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from atoms_os import ledger as _ledger
    from atoms_os.gates import activity_hook

DEFAULT_LIMIT = 4
STALE_MINUTES = 15
CLAIM_SECONDS = 120
SLACK_SECONDS = 5  # the asynchronous activity hook writes its rows a moment late
DEFAULT_TOOLS = ("Agent", "Task")

CLAIMS_SCHEMA = ("CREATE TABLE IF NOT EXISTS claims(id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT NOT NULL, "
                 "session TEXT NOT NULL, kind TEXT NOT NULL)")


def agent_limit() -> int:
    try:
        return max(0, int(os.environ.get("ATOMS_MAX_SUBAGENTS") or DEFAULT_LIMIT))
    except ValueError:
        return DEFAULT_LIMIT


def gated_tools() -> tuple[str, ...]:
    """Tool names that start a subagent: ``ATOMS_GATED_TOOLS`` (comma-separated), else ``Agent`` and ``Task``."""
    names = tuple(n.strip() for n in (os.environ.get("ATOMS_GATED_TOOLS") or "").split(",") if n.strip())
    return names or DEFAULT_TOOLS


def ledger_path() -> Path:
    """The one ledger path rule of atoms-os (see ``atoms_os.ledger.default_db``)."""
    return _ledger.default_db()


def claims_path() -> Path:
    return Path(os.environ.get("ATOMS_GATE_CLAIMS_DB") or ledger_path().with_name("gate_claims.sqlite"))


def when(text: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text)


def ensure_activity(ledger) -> None:
    """First use: create the ledger file and its empty activity table, so a fresh setup reads as zero running
    subagents instead of failing. An existing activity table is not touched."""
    path = Path(ledger)
    if path.exists():
        con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
        try:
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='activity'").fetchone():
                return
        finally:
            con.close()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=5)
    try:
        con.executescript(activity_hook.SCHEMA)
        con.commit()
    finally:
        con.close()


def read_ledger(ledger, now):
    """Read-only connection to the ledger and the activity rows of the last STALE_MINUTES + 10 minutes, newest first."""
    ensure_activity(ledger)
    con = sqlite3.connect(f"{Path(ledger).resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    cutoff = now - datetime.timedelta(minutes=STALE_MINUTES + 10)
    rows = []
    for rid, t, session, agent, event in con.execute("SELECT id, time, session, agent, event FROM activity ORDER BY id DESC"):
        t = when(t)
        if t < cutoff:
            break
        rows.append((rid, t, session or "", agent or "", event or ""))
    return con, rows


def running_subagents(con, rows, now):
    """(session, agent type) -> number of subagents of that type still running."""
    fresh = now - datetime.timedelta(minutes=STALE_MINUTES)
    gap = datetime.timedelta(minutes=STALE_MINUTES)
    pairs = {(s, a) for rid, t, s, a, e in rows if a != "main" and s and t > fresh}
    running = {}
    for session, agent in pairs:
        times_events = [(when(t), e) for t, e in con.execute(
            "SELECT time, event FROM activity WHERE session=? AND agent=? ORDER BY id", (session, agent))]
        start = len(times_events) - 1  # the burst of activity that reaches now: no silence longer than `gap` inside it
        while start > 0 and times_events[start][0] - times_events[start - 1][0] <= gap:
            start -= 1
        open_ = 0
        for t, e in times_events[start:]:
            if e == "SubagentStart":
                open_ += 1
            elif e == "SubagentStop":
                open_ = max(0, open_ - 1)
        if open_:
            running[(session, agent)] = open_
    return running


def pending_claims(rows, claims, now):
    """Approved starts the activity feed does not show yet: {session: number of subagents}."""
    live = [(when(t), s) for t, s, k in claims
            if k == "agent" and now - when(t) <= datetime.timedelta(seconds=CLAIM_SECONDS)]
    slack = datetime.timedelta(seconds=SLACK_SECONDS)
    pending = {}
    for session in {s for t, s in live}:
        mine = [t for t, s in live if s == session]
        seen = sum(1 for rid, t, s, a, e in rows if s == session and e == "SubagentStart" and t >= min(mine) - slack)
        if len(mine) > seen:
            pending[session] = len(mine) - seen
    return pending


def evaluate(hook: dict, now=None, ledger=None, claims_db=None, limit=None, tools=None):
    """Return None to allow, or the reason text to deny. Writes a claim when it allows a subagent start.
    ``tools``: the gated tool names (default :func:`gated_tools`)."""
    if hook.get("tool_name", "") not in (gated_tools() if tools is None else tuple(tools)):
        return None
    caller = str(hook.get("session_id") or "")[:8]
    if not caller:
        raise ValueError("hook input has no session_id")
    limit = agent_limit() if limit is None else limit
    now = now or datetime.datetime.now(datetime.timezone.utc)
    cpath = Path(claims_db) if claims_db else claims_path()
    cpath.parent.mkdir(parents=True, exist_ok=True)
    claims_con = sqlite3.connect(cpath, timeout=5, isolation_level=None)
    try:
        claims_con.execute(CLAIMS_SCHEMA)
        claims_con.execute("BEGIN IMMEDIATE")  # one decision at a time: parallel starts must see each other's claims
        claims_con.execute("DELETE FROM claims WHERE time < ?",
                           ((now - datetime.timedelta(days=1)).isoformat(timespec="seconds"),))
        claims = claims_con.execute("SELECT time, session, kind FROM claims").fetchall()
        con, rows = read_ledger(ledger or ledger_path(), now)
        try:
            subagents = running_subagents(con, rows, now)
            pending = pending_claims(rows, claims, now)
        finally:
            con.close()
        units = sum(subagents.values()) + sum(pending.values())
        if units >= limit:
            claims_con.execute("COMMIT")
            parts = []
            if subagents:
                parts.append("running subagents: " + ", ".join(f"{s}/{a} x{n}" for (s, a), n in sorted(subagents.items())))
            if pending:
                parts.append(f"approved a moment ago and not yet visible: {sum(pending.values())}")
            return (f"Subagent gate: at most {limit} subagents may run at the same time (ATOMS_MAX_SUBAGENTS). "
                    f"Now {units} agents are working ({'; '.join(parts) or 'none visible'}; this call is from {caller}). "
                    f"Do not start another agent. Do the work in this session, or wait until one finishes "
                    f"(a finished subagent stops counting at once, a silent one after {STALE_MINUTES} minutes). "
                    f"If another agent is really needed, ask the user to raise the limit.")
        claims_con.execute("INSERT INTO claims (time, session, kind) VALUES (?,?,?)",
                           (now.isoformat(timespec="seconds"), caller, "agent"))
        claims_con.execute("COMMIT")
        return None
    except BaseException:
        if claims_con.in_transaction:
            claims_con.execute("ROLLBACK")
        raise
    finally:
        claims_con.close()


def main() -> None:
    try:
        reason = evaluate(json.loads(sys.stdin.read() or "{}"))
    except Exception as e:
        print(f"subagent_gate: internal error, the gate did NOT check this call: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(1)
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))
    sys.exit(0)


if __name__ == "__main__":
    main()
