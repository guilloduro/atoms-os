# Gates: operating rules enforced by hooks

## The idea

Teams that work with AI agents write their rules into instruction files: question every requirement, do not start ten
agents at once, record what you ship. Instructions are requests. Over a long session they compete with everything
else in the context, and nothing stops a call that breaks them. A hook that the agent harness runs on every prompt or
tool call is different: it is deterministic code that always runs, and it can add context or refuse an action.

The gates are small hooks of that kind, for Claude Code and git. They read JSON on stdin and answer on stdout, use
only the Python standard library, and fail open: an error inside a hook never blocks the user's prompt, tool call or
push. Telemetry is privacy-first: the activity feed records what an agent is doing in one line, never the prompt,
the command text or file contents.

## What is built and tested

`src/atoms_os/gates/`:

| module | harness event | what it does |
|---|---|---|
| `prompt_gate.py` | UserPromptSubmit | injects a rules block as `additionalContext` on every prompt. Default rules: the bundled `algorithm.md` (question each requirement with a named owner and reason, delete, simplify, accelerate, automate). Prompts over 600 characters of the user's own words (tagged system notes stripped) also get "answer every point, numbered". Rules file: `--rules PATH` or `ATOMS_PROMPT_RULES`. |
| `activity_hook.py` | PreToolUse, UserPromptSubmit, Stop, SubagentStart, SubagentStop (async) | appends one row to an append-only `activity` table in the ledger file: time (UTC), short session id, agent type, event, tool, and a one-line description (the agent's own command description, a short file path, a search pattern, a web host). |
| `subagent_gate.py` | PreToolUse, matcher `Agent\|Task` | denies a new subagent when running subagents (from the activity feed) plus pending claims reach `ATOMS_MAX_SUBAGENTS` (default 4). Gated tool names: `ATOMS_GATED_TOOLS` (comma-separated, default `Agent,Task`); the hook matcher in the settings must cover the same names. Claims are written in a `BEGIN IMMEDIATE` transaction, so several starts issued in one turn see each other. It reads the activity table read-only; on first use, when the ledger file or its activity table does not exist yet, it creates the empty table (zero running) and enforces the cap from the first call. It never writes rows to the ledger. On an internal error (for example hook input without a session id) it exits 1 with a message, which Claude Code treats as non-blocking: that call is not checked. |
| `push_trace.py` | git pre-push | records every push as a ledger event: repo name, repo folder name, remote name and cleaned URL, branch, old and new sha, commits (sha, UTC time, subject) and changed files with line counts. Stores no e-mail addresses, no credentials (user info is stripped from URLs) and no absolute local paths (a remote on the local disk is stored as `local:<folder name>`). Never blocks a push. `install` writes the hook (refuses to overwrite a foreign hook or a `core.hooksPath` setup); `backfill` recovers past pushes from the remote-tracking reflogs. |

File locations, one rule for every module (`atoms_os.ledger.default_db()`, which the hooks call): `ATOMS_LEDGER_DB`,
else `$CLAUDE_PROJECT_DIR/.atoms/ledger.sqlite`, else `./.atoms/ledger.sqlite` under the current directory (for the
git hook: the top of the working tree). `push_trace install --db PATH` bakes a fixed path into the hook instead. The
subagent gate keeps its claims in `ATOMS_GATE_CLAIMS_DB`, else `gate_claims.sqlite` next to the ledger.

Tests: 43 tests in three files.

    python -m pytest tests/test_gates_subagent.py tests/test_gates_prompt_activity.py tests/test_gates_push_trace.py -q -p no:cacheprovider

- `test_gates_subagent.py` (21): cap across sessions, finished and silent subagents, ghost starts before a long
  silence, parallel starts in one turn, claim expiry, time-zone offsets, limit from the environment, the gate never
  writes to an existing activity table, CLI deny format, CLI internal error; the cap on first use with no ledger and
  with a ledger that has no activity table, the same through the CLI (four starts, limit 1: one allowed, three
  denied), `Task` gated by default, gated tool names from `ATOMS_GATED_TOOLS`, one ledger path rule across modules,
  UTC times.
- `test_gates_prompt_activity.py` (11): rules block always present, long-message rule, system notes not counted,
  bad input, rules from argument and environment, unreadable rules print nothing; activity rows hold no prompt,
  command text or file content, the hook never fails, the table is append-only.
- `test_gates_push_trace.py` (10, needs git): one ordered event per push with commits and files, a ledger failure does
  not block the push, `--db` baked into the hook, foreign hooks kept and install idempotent, backfill once,
  credential stripping; no absolute local paths in the stored events, local remotes reduced to their folder name,
  UTC times, the hook without `--db` following the one ledger path rule.

## Run the examples

    python examples/gates/demo.py

It feeds synthetic hook events to the hooks in a temporary folder: the prompt gate's injected text, the activity row
for a shell command (the command text with an example secret is not stored), the subagent gate allowing two starts
and denying the third with `ATOMS_MAX_SUBAGENTS=2`, and, on a fresh setup with no ledger and a limit of 1, an `Agent`
start allowed and a following `Task` start denied.

To use the hooks in Claude Code, merge `examples/gates/claude-code-settings.example.json` into `.claude/settings.json`.
The example runs the scripts from a clone of this repository (`$CLAUDE_PROJECT_DIR/src/atoms_os/gates/...`). In
another project with atoms-os installed, use `python -m atoms_os.gates.activity_hook` (and so on) as the command
instead. On macOS and Linux the interpreter may be `python3`.

To trace pushes in a repository:

    python -m atoms_os.gates.push_trace install path/to/repo [--db path/to/ledger.sqlite]

## Limitations

- The subagent gate counts only what the activity hook sees. Sessions without the hook, or other tools, are invisible
  to it. Running and silent subagents are inferred from timestamps (15 minutes of silence means stopped), which is a
  heuristic. Tools that start subagents under a name not in `ATOMS_GATED_TOOLS` (and the settings matcher) pass
  unchecked.
- The subagent gate fails open: an internal error lets that call through, with a visible message.
- The rules block is advisory context for the model. It makes the rules present on every turn; it does not check
  that they were followed.
- `push_trace` guesses the client (Claude Code, Codex, or a person) from environment variables and marks the guess.
- Hook input fields follow the Claude Code hooks documentation at the time of writing; other harnesses need small
  adapters.

## Next

- Gates that check outputs, not only inputs: for example, refuse a numeric requirement limit that has no named owner.
- Adapters for other agent harnesses that expose pre-tool and prompt hooks.
- A read-only local dashboard over the activity feed and ledger events.
