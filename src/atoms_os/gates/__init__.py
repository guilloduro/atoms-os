"""Agent-harness hooks that enforce operating rules in code.

A rule written in a Markdown file is a request; a hook that runs on every prompt or tool call is a gate. These
modules are small command-line hooks for Claude Code (and, for ``push_trace``, git) that read JSON on stdin and
answer on stdout. They are stdlib-only and can be run as modules (``python -m atoms_os.gates.<name>``) or as plain
scripts, so they work from a clone without installation.

    activity_hook   privacy-first telemetry: one row per tool call, prompt, stop and subagent start/stop
    subagent_gate   PreToolUse gate: caps the number of subagents running at once (race-safe)
    prompt_gate     UserPromptSubmit hook: injects a rules block (default: the five-step engineering algorithm)
    push_trace      git pre-push hook: records every push as a ledger event

All hooks fail open: an error inside a hook never blocks the user's prompt, tool call or push.
"""
