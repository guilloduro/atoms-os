"""Tests for atoms_os.gates.prompt_gate and atoms_os.gates.activity_hook, run the way Claude Code runs them:
JSON on stdin, hook JSON (or nothing) on stdout, exit code 0."""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from atoms_os.gates import activity_hook, prompt_gate

PROMPT_GATE = Path(prompt_gate.__file__)
ACTIVITY = Path(activity_hook.__file__)


def run(script, stdin, *args, env=None):
    e = {k: v for k, v in os.environ.items() if k not in ("ATOMS_PROMPT_RULES", "ATOMS_LEDGER_DB", "CLAUDE_PROJECT_DIR")}
    e.update(env or {})
    p = subprocess.run([sys.executable, str(script), *args], input=stdin.encode("utf-8"), capture_output=True,
                       timeout=30, env=e)
    assert p.returncode == 0, p.stderr
    return p.stdout.decode("utf-8")


def ctx(stdin, *args, env=None):
    out = json.loads(run(PROMPT_GATE, stdin, *args, env=env))["hookSpecificOutput"]
    assert out["hookEventName"] == "UserPromptSubmit"
    return out["additionalContext"]


def test_short_prompt_gets_the_algorithm_only():
    c = ctx(json.dumps({"prompt": "Size the bracket for a 50 N load."}))
    assert c.startswith("ENGINEERING ALGORITHM") and "named owner" in c and "Automate last" in c
    assert prompt_gate.LONG_MESSAGE not in c


def test_long_prompt_also_gets_answer_every_point():
    c = ctx(json.dumps({"prompt": "Please check the bracket. " * 40}))
    assert c.startswith("ENGINEERING ALGORITHM") and c.endswith(prompt_gate.LONG_MESSAGE)


def test_tagged_system_notes_do_not_count_as_a_long_message():
    note = '<agent-message from="abc123">\n' + "subagent report detail " * 60 + "\n</agent-message>"
    c = ctx(json.dumps({"prompt": note + "\nok, continue"}))
    assert prompt_gate.LONG_MESSAGE not in c
    assert prompt_gate.own_words(note + "x").strip() == "x"


def test_never_fails_the_prompt_on_bad_input():
    assert ctx("not json").startswith("ENGINEERING ALGORITHM")
    assert ctx("").startswith("ENGINEERING ALGORITHM")
    assert ctx("[1, 2]").startswith("ENGINEERING ALGORITHM")


def test_rules_file_from_argument_and_environment(tmp_path):
    rules = tmp_path / "rules.md"
    rules.write_text("TEAM RULES: cite a source for every number.\n", encoding="utf-8")
    assert ctx(json.dumps({"prompt": "hi"}), "--rules", str(rules)) == "TEAM RULES: cite a source for every number."
    assert ctx(json.dumps({"prompt": "hi"}), env={"ATOMS_PROMPT_RULES": str(rules)}).startswith("TEAM RULES")


def test_unreadable_rules_print_nothing_and_exit_0(tmp_path):
    assert run(PROMPT_GATE, json.dumps({"prompt": "hi"}), "--rules", str(tmp_path / "missing.md")) == ""
    assert run(PROMPT_GATE, "{}", "--no-such-flag") == ""


def test_bundled_rules_block_is_short():
    assert len(prompt_gate.DEFAULT_RULES.read_text(encoding="utf-8")) < 1200


def rows(db):
    con = sqlite3.connect(db)
    r = con.execute("SELECT session, agent, event, tool, what FROM activity ORDER BY id").fetchall()
    con.close()
    return r


def test_activity_hook_records_descriptions_never_command_text_or_prompts(tmp_path):
    db = tmp_path / "ledger.sqlite"
    env = {"ATOMS_LEDGER_DB": str(db)}
    secret = "curl -H 'Authorization: Bearer sk-SECRET' https://example.invalid"
    for h in (
        {"session_id": "s1234567-xx", "hook_event_name": "UserPromptSubmit", "prompt": "my private prompt text"},
        {"session_id": "s1234567-xx", "hook_event_name": "PreToolUse", "tool_name": "Bash",
         "tool_input": {"command": secret, "description": "Fetch the test fixture"}},
        {"session_id": "s1234567-xx", "hook_event_name": "PreToolUse", "tool_name": "Write",
         "tool_input": {"file_path": "/home/user/project/src/pkg/model.py", "content": "SECRET CONTENT"}},
        {"session_id": "s1234567-xx", "hook_event_name": "SubagentStart", "agent_type": "Explore"},
    ):
        assert run(ACTIVITY, json.dumps(h), env=env) == ""
    r = rows(db)
    assert [x[4] for x in r] == ["new user prompt", "Fetch the test fixture", "writing src/pkg/model.py",
                                 "started subagent Explore"]
    assert r[0][0] == "s1234567" and r[3][1] == "Explore"
    dump = json.dumps(r)
    assert "sk-SECRET" not in dump and "private prompt" not in dump and "SECRET CONTENT" not in dump


def test_activity_hook_never_fails(tmp_path):
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    assert run(ACTIVITY, "not json", env={"ATOMS_LEDGER_DB": str(tmp_path / "l.sqlite")}) == ""
    # the ledger cannot be created (its parent is a file): still exit 0
    assert run(ACTIVITY, json.dumps({"hook_event_name": "Stop"}), env={"ATOMS_LEDGER_DB": str(blocker / "l.sqlite")}) == ""


def test_activity_table_is_append_only(tmp_path):
    db = tmp_path / "l.sqlite"
    activity_hook.record({"hook_event_name": "Stop", "session_id": "abc"}, db=db)
    con = sqlite3.connect(db)
    try:
        for sql in ("UPDATE activity SET what='x'", "DELETE FROM activity"):
            try:
                con.execute(sql)
                raise AssertionError(sql + " was allowed")
            except sqlite3.IntegrityError:
                pass
    finally:
        con.close()


def test_activity_default_path_prefers_the_project_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("ATOMS_LEDGER_DB", raising=False)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    assert activity_hook.ledger_path() == tmp_path / ".atoms" / "ledger.sqlite"
