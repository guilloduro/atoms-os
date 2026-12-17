"""Tests for atoms_os.gates.subagent_gate (ported from the original acceptance tests).

Temporary ledger and claims files only, built with the real ``activity`` schema from activity_hook.
"""
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from atoms_os.gates import activity_hook
from atoms_os.gates import subagent_gate as gate

SCRIPT = Path(gate.__file__)
TZ = dt.timezone(dt.timedelta(hours=1))
NOW = dt.datetime(2026, 1, 15, 12, 0, 0, tzinfo=TZ)
ME = "aaaaaaaa"
LIMIT = gate.DEFAULT_LIMIT
AGENT = {"tool_name": "Agent", "tool_input": {"description": "x"}}


class Ledger:
    def __init__(self, tmp_path):
        self.db = tmp_path / "ledger.sqlite"
        self.claims = tmp_path / "claims.sqlite"
        con = sqlite3.connect(self.db)
        con.executescript(activity_hook.SCHEMA)
        con.commit()
        con.close()

    def row(self, session, minutes_ago=0.0, event="PreToolUse", agent="main", tool="Bash", seconds_ago=0.0):
        t = NOW - dt.timedelta(minutes=minutes_ago, seconds=seconds_ago)
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO activity (time, session, agent, event, tool, what) VALUES (?,?,?,?,?,?)",
                    (t.isoformat(timespec="seconds"), session, agent, event, tool, "test"))
        con.commit()
        con.close()

    def ask(self, hook_input, session=ME, now=NOW, limit=LIMIT):
        h = {"session_id": session + "-1111-2222", "hook_event_name": "PreToolUse", **hook_input}
        return gate.evaluate(h, now=now, ledger=self.db, claims_db=self.claims, limit=limit)


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path)


def running(ledger, agent, n=1, session=ME):
    for _ in range(n):
        ledger.row(session, 3, event="SubagentStart", agent=agent, tool="")
    ledger.row(session, 0.5, agent=agent)


def test_one_below_the_cap_allows_another_subagent(ledger):
    ledger.row(ME, 1)
    running(ledger, "reviewer", n=LIMIT - 1)
    assert ledger.ask(AGENT) is None


def test_the_cap_counts_subagents_of_every_session(ledger):
    ledger.row(ME, 1)
    running(ledger, "researcher", n=LIMIT - 1)
    running(ledger, "analyst", session="bbbbbbbb")  # another session's subagent counts too
    reason = ledger.ask(AGENT)
    assert reason and "bbbbbbbb/analyst" in reason and f"Now {LIMIT} agents are working" in reason


def test_a_finished_subagent_does_not_count(ledger):
    ledger.row(ME, 5, event="SubagentStart", agent="fork", tool="")
    ledger.row(ME, 1, event="SubagentStop", agent="fork", tool="")
    assert ledger.ask(AGENT, limit=1) is None


def test_main_session_activity_is_not_a_subagent(ledger):
    for s in ("bbbbbbbb", "cccccccc", "dddddddd", "eeeeeeee", "ffffffff"):
        ledger.row(s, 1)
    assert ledger.ask(AGENT, limit=1) is None


def test_a_subagent_start_from_before_a_long_silence_is_a_ghost(ledger):
    ledger.row(ME, 40, event="SubagentStart", agent="fork", tool="")  # killed, never stopped
    ledger.row(ME, 38, agent="fork")
    ledger.row(ME, 2, event="SubagentStart", agent="fork", tool="")  # a later, complete run
    ledger.row(ME, 1, event="SubagentStop", agent="fork", tool="")
    assert ledger.ask(AGENT, limit=1) is None


def test_a_subagent_that_went_silent_for_fifteen_minutes_does_not_count(ledger):
    ledger.row(ME, 20, event="SubagentStart", agent="fork", tool="")
    ledger.row(ME, 18, agent="fork")
    assert ledger.ask(AGENT, limit=1) is None


def test_parallel_agents_in_one_turn_see_each_others_claims(ledger):
    """The feed shows a SubagentStart only seconds later, so the gate keeps its own claims."""
    ledger.row(ME, 0.1)
    for _ in range(LIMIT):
        assert ledger.ask(AGENT) is None
    over = ledger.ask(AGENT)
    assert over and "approved a moment ago" in over
    # one of them now shows in the feed: counted once (claims + running = LIMIT), not twice
    ledger.row(ME, 0, seconds_ago=-3, event="SubagentStart", agent="fork", tool="")
    again = ledger.ask(AGENT, now=NOW + dt.timedelta(seconds=10))
    assert again and f"Now {LIMIT} agents are working" in again


def test_claims_expire(ledger):
    ledger.row(ME, 0.1)
    assert ledger.ask(AGENT, limit=1) is None
    assert ledger.ask(AGENT, limit=1)
    later = NOW + dt.timedelta(seconds=gate.CLAIM_SECONDS + 1)
    assert ledger.ask(AGENT, now=later, limit=1) is None


def test_times_with_another_utc_offset_compare_correctly(ledger):
    ledger.row(ME, 0.1)
    running(ledger, "fork", n=LIMIT)  # written with +01:00
    assert ledger.ask(AGENT, now=NOW.astimezone(dt.timezone.utc))


def test_tools_that_are_not_gated_pass(ledger):
    running(ledger, "fork", n=LIMIT)
    assert ledger.ask({"tool_name": "Bash", "tool_input": {"command": "ls"}}) is None


def test_limit_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("ATOMS_MAX_SUBAGENTS", "2")
    assert gate.agent_limit() == 2
    monkeypatch.setenv("ATOMS_MAX_SUBAGENTS", "not a number")
    assert gate.agent_limit() == gate.DEFAULT_LIMIT
    monkeypatch.delenv("ATOMS_MAX_SUBAGENTS")
    assert gate.agent_limit() == gate.DEFAULT_LIMIT


def test_the_gate_never_writes_to_an_existing_activity_table(ledger):
    running(ledger, "fork", n=LIMIT)
    before = ledger.db.read_bytes()
    ledger.ask(AGENT)
    ledger.ask(AGENT, limit=LIMIT + 5)
    assert ledger.db.read_bytes() == before


def run_cli(tmp, ledger_db, stdin, limit=None):
    env = {**os.environ, "ATOMS_LEDGER_DB": str(ledger_db), "ATOMS_GATE_CLAIMS_DB": str(tmp / "cli_claims.sqlite")}
    env.pop("ATOMS_MAX_SUBAGENTS", None)
    if limit is not None:
        env["ATOMS_MAX_SUBAGENTS"] = str(limit)
    return subprocess.run([sys.executable, str(SCRIPT)], input=stdin, capture_output=True, text=True, env=env)


def test_cli_denies_with_the_hook_output_format(tmp_path):
    led = Ledger(tmp_path)
    now = dt.datetime.now().astimezone()
    con = sqlite3.connect(led.db)
    started = (now - dt.timedelta(minutes=3)).isoformat(timespec="seconds")
    for _ in range(2):
        con.execute("INSERT INTO activity (time, session, agent, event, tool, what) VALUES (?,?,?,?,?,?)",
                    (started, "bbbbbbbb", "fork", "SubagentStart", "", "test"))
    con.execute("INSERT INTO activity (time, session, agent, event, tool, what) VALUES (?,?,?,?,?,?)",
                (now.isoformat(timespec="seconds"), "bbbbbbbb", "fork", "PreToolUse", "Bash", "test"))
    con.commit()
    con.close()
    hook = json.dumps({"session_id": "aaaaaaaa-1", "hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {}})
    out = run_cli(tmp_path, led.db, hook, limit=2)
    assert out.returncode == 0, out.stderr
    body = json.loads(out.stdout)["hookSpecificOutput"]
    assert body["hookEventName"] == "PreToolUse" and body["permissionDecision"] == "deny"
    assert "bbbbbbbb" in body["permissionDecisionReason"]
    allowed = run_cli(tmp_path, led.db, hook, limit=3)
    assert allowed.returncode == 0 and allowed.stdout == ""
    free = run_cli(tmp_path, led.db, json.dumps({"session_id": "aaaaaaaa-1", "tool_name": "Bash", "tool_input": {}}))
    assert free.returncode == 0 and free.stdout == ""


def test_cli_internal_error_exits_1_with_a_visible_message(tmp_path):
    no_session = run_cli(tmp_path, tmp_path / "x.sqlite", json.dumps({"tool_name": "Agent", "tool_input": {}}))
    assert no_session.returncode == 1 and "subagent_gate: internal error" in no_session.stderr
    bad = run_cli(tmp_path, tmp_path / "x.sqlite", "not json")
    assert bad.returncode == 1 and "subagent_gate: internal error" in bad.stderr


# --- regression tests: first use on a fresh setup, configurable gated tools, one ledger path rule ---

def test_the_cap_holds_on_first_use_without_a_ledger(tmp_path):
    db, claims = tmp_path / "fresh" / "ledger.sqlite", tmp_path / "fresh" / "claims.sqlite"
    h = {"session_id": ME + "-1", "hook_event_name": "PreToolUse", **AGENT}
    assert gate.evaluate(h, now=NOW, ledger=db, claims_db=claims, limit=1) is None
    second = gate.evaluate(h, now=NOW, ledger=db, claims_db=claims, limit=1)
    assert second and "approved a moment ago" in second


def test_the_cap_holds_when_the_ledger_has_no_activity_table(tmp_path):
    from atoms_os import ledger as lg
    db = tmp_path / "ledger.sqlite"
    lg.emit("tool", "run", "part", "events only, no activity table yet", db=db, mirror=False)
    h = {"session_id": ME + "-1", "hook_event_name": "PreToolUse", **AGENT}
    assert gate.evaluate(h, now=NOW, ledger=db, claims_db=tmp_path / "c.sqlite", limit=1) is None
    assert gate.evaluate(h, now=NOW, ledger=db, claims_db=tmp_path / "c.sqlite", limit=1)
    assert lg.verify(db) == (True, 1), "creating the activity table leaves the event chain intact"


def test_cli_first_use_enforces_the_cap(tmp_path):
    """Reviewer's scenario: no ledger yet, ATOMS_MAX_SUBAGENTS=1, four starts. Before the fix all four exited 1
    (a non-blocking error), so all four were allowed."""
    hook = json.dumps({"session_id": "aaaaaaaa-1", "hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {}})
    outs = [run_cli(tmp_path, tmp_path / "new" / "ledger.sqlite", hook, limit=1) for _ in range(4)]
    assert [o.returncode for o in outs] == [0, 0, 0, 0], [o.stderr for o in outs]
    assert outs[0].stdout == ""
    for o in outs[1:]:
        assert json.loads(o.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_task_tool_is_gated_by_default(ledger):
    ledger.row(ME, 0.1)
    assert set(gate.gated_tools()) == {"Agent", "Task"}
    assert ledger.ask({"tool_name": "Task", "tool_input": {}}, limit=1) is None
    assert ledger.ask({"tool_name": "Task", "tool_input": {}}, limit=1), "a Task start counts against the same cap"
    assert ledger.ask(AGENT, limit=1)


def test_gated_tool_names_are_configurable(ledger, monkeypatch):
    monkeypatch.setenv("ATOMS_GATED_TOOLS", "Spawn, Delegate")
    assert set(gate.gated_tools()) == {"Spawn", "Delegate"}
    assert ledger.ask(AGENT, limit=0) is None, "Agent is no longer gated"
    assert ledger.ask({"tool_name": "Delegate", "tool_input": {}}, limit=0)
    monkeypatch.setenv("ATOMS_GATED_TOOLS", " ")
    assert set(gate.gated_tools()) == {"Agent", "Task"}


def test_all_modules_use_one_ledger_path_rule(tmp_path, monkeypatch):
    from atoms_os import ledger as lg
    monkeypatch.delenv("ATOMS_LEDGER_DB", raising=False)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    cases = [{}, {"CLAUDE_PROJECT_DIR": str(tmp_path / "proj")},
             {"CLAUDE_PROJECT_DIR": str(tmp_path / "proj"), "ATOMS_LEDGER_DB": str(tmp_path / "x.sqlite")}]
    expected = [tmp_path / ".atoms" / "ledger.sqlite", tmp_path / "proj" / ".atoms" / "ledger.sqlite",
                tmp_path / "x.sqlite"]
    for env, want in zip(cases, expected):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        assert Path(lg.default_db()).resolve() == want.resolve()
        assert Path(gate.ledger_path()).resolve() == want.resolve()
        assert Path(activity_hook.ledger_path()).resolve() == want.resolve()


def test_gate_and_activity_times_are_utc(tmp_path):
    db = tmp_path / "l.sqlite"
    activity_hook.record({"hook_event_name": "Stop", "session_id": "abc"}, db=db)
    gate.evaluate({"session_id": ME + "-1", **AGENT}, ledger=db, claims_db=tmp_path / "c.sqlite", limit=5)
    for path, sql in ((db, "SELECT time FROM activity"), (tmp_path / "c.sqlite", "SELECT time FROM claims")):
        con = sqlite3.connect(path)
        t = con.execute(sql).fetchone()[0]
        con.close()
        assert t.endswith(("+00:00", "Z")), t
