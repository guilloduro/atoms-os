# Agents: a request queue where language models write and deterministic code decides

## The idea

When AI agents do a real share of engineering work, the dangerous part is not the text they write. It is the
decisions around that text: who may start which job, who approved it, who it was routed to and on which model, in
what order work is done, and whether the history was changed afterwards. If those decisions live in a prompt, a
model can ignore them. Here they live in plain code with tests. Agents and people write requests and results; the
queue decides whether a move is allowed, and refuses with the name of the rule when it is not.

The pieces are deliberately ordinary. Requests sit in one SQLite file and move through a fixed state machine. Every
move is checked and written in one locked transaction and appended to a hash-chained log that refuses edits.
Routing comes from a versioned `rules.json`, and the version is stamped on every routing event. Nothing can be
claimed until a named human approver's approval is in the log, and only a named human approver accepts the result.
Members (people and agents) are Markdown files, so hiring an agent means writing its file, and a new agent starts on
probation, which narrows what it may do until a person ends it.

## What is built and tested

`src/atoms_os/agents/` (stdlib only):

| file | what it does |
|---|---|
| `workqueue.py` | SQLite queue: states `new, classified, approved, doing, review, done, rejected`; `add_request`, `act` (classify, approve, reject, claim, submit, accept, rework, release, reassign, comment), `feedback`, `attach`, `standing`, `stalled`, `today`, `record`, `next_for`, `backup`; hash-chained append-only `events` table with `verify_log` (incremental from checkpoints, or full); `anchor_head` |
| `routing.py` | `classify` from `rules.json` (title prefix, keyword patterns, priority bonuses, clamped to `priority.range`), `approvers`, `dispatcher`, `evaluate_routing` (exact-match score of a router on labelled cases) |
| `roster.py` | members as Markdown with front matter; `check_roster` (required fields, unique ids, valid check digits, status `active` or `probation`, known permissions, known departments, allowed models, every reporting chain ends at a person, no loops); `hire` (writes a new file only, agents on probation); `remember` (feedback becomes memory) |
| `staff_id.py` | 8-digit staff numbers: keyed Feistel permutation with cycle walking (a bijection, so no collisions) plus a Damm check digit (catches every single-digit error and adjacent swap) |
| `staffing.py` | team sheets: the configured staffer selects 1..n agent profiles and a lead; the original prompt is copied byte for byte into its own file and the sheet keeps its SHA-256; run plan is lead, members in batches of at most `parallel`, lead again |
| `cli.py` | `python -m atoms_os.agents list / show / add / act / next / roster / verify / eval` |

Permissions are the words in a member's `can` list. The roster check refuses any other word:

| permission | lets the member |
|---|---|
| `approve` | approve, reject, accept, rework, release, but only if the member is also a person listed in `approval.approvers` |
| `classify` | re-classify a request |
| `reassign` | change a request's assignee, kind, model, effort or priority |
| `claim` | claim a request the rules routed to it |
| `claim:*`, `claim:<kind>` | claim any request, or any request of that kind, whoever it was routed to |

Comments need no permission; any roster member may comment.

Rules enforced in `act`, inside one `BEGIN IMMEDIATE` transaction so two workers cannot both pass a check before
either writes:

- approve, reject, accept, rework and release: only a person (kind `human`) listed in `approval.approvers` who holds
  `approve`. An agent cannot do any of them, whatever its `can` list says, so no agent accepts its own work or
  anyone else's. A person who is not listed is refused too;
- a claim needs an `approve` event for that request in the log; forcing the status column is not enough;
- claim: the routed assignee holding `claim`, or a member holding `claim:*` or `claim:<kind>`;
- submit: only the current assignee, i.e. the member who holds the claim;
- reassign: needs `reassign`, and every new value must come from the rules: the assignee on the roster, the kind in
  `kinds`, the model in `models`, the effort in `efforts`, the priority an integer inside `priority.range`;
- reject, rework and release need a reason;
- the status changes only from the state just checked (compare-and-set).

Probation, one rule: an agent whose roster status is `probation` works only on what the rules routed to it. It
claims only as the routed assignee (its `claim:*` and `claim:<kind>` grants are ignored until probation ends) and it
may not reassign. Like every result, its work goes to `review` and waits for a listed human approver. `standing`
reports when it has enough scored work to leave probation (`rules.json` `probation`); a person ends probation by
changing the status line in its file.

`hire` writes a new member file and refuses, with nothing written, when the name or its file name is taken (for
example `Test Engineer` would be written to `test-engineer.md`), when the manager is not on the roster, when a
front-matter field is not one line, when `can` holds an unknown permission, or when an agent has no model (none given
and no `default_model` in the rules) or a model or effort the rules do not list. It then runs the roster check and
removes the file again if the hire added a problem.

The work order is Smith's rule (weighted shortest processing time): value `2^(priority-1)` divided by the kind's
typical size, with the priority clamped to `priority.range` first so no stored value can overflow the score. On one
worker this order minimises total value-weighted completion time (W. E. Smith, 1956); a test checks it against every
permutation of 200 random six-job sets.

The log lives in the same database as the requests because a move and its event must commit together. Each event's
hash is the SHA-256 of the canonical JSON list `[prev_hash, request_id, time, actor, action, detail]`, so text cannot
be moved from one field into the next without breaking the chain. `verify_log` returns `(True, n)` when all `n`
events check out and `(False, n)` with `n` the number of valid events before the first broken one, the same
convention as `atoms_os.ledger.verify`. The full check also compares every stored checkpoint, so events cut from the
end below a checkpoint are caught. `anchor_head` writes the verified head hash into the project ledger
(`atoms_os.ledger`), a separate hash-chained file, so a rewrite of the whole queue log can be detected by comparing
heads.

Staffing: the staffer named in `rules.json` `staffing.staffer` is the only member whose selection passes (`selected_by`
must match). The prompt is copied byte for byte into `<sheet>.prompt.txt`; the sheet stores that file name and its
SHA-256. `check` and every `brief` re-hash the file and refuse a missing or changed prompt. This catches accidental
edits and a sheet that drifted from its prompt; it is not a security boundary, because whoever can write both files
can change the prompt and the hash together.

Tests: `tests/test_agents.py` (27 tests) and `tests/test_agents_staffing.py` (7 tests), 34 in total, each on its own
temporary database: request lifecycle, the approval gate (forced status, agent and non-approver refused), reasons
for reject/rework/release, reassign (permission, every value checked, probation), claim (permission, routing, explicit
grants, probation), submit only by the assignee, no agent accepting work even with `approve`, append-only triggers
and tamper detection (full and incremental, text moved between fields, a cut tail), anchoring, two-connection
interleaving at the worst moment, six threads racing for one claim (exactly one wins), stalled work, daily report,
Smith's rule by brute force and a bounded score, the Damm table properties by brute force, Feistel bijection, staff
key from env or file, roster checks, hiring (name and file collisions, unknown permissions, one-line fields, model
defaults, the roster check after writing), the CLI, and every staffing rule (prompt file re-hashed, only the
configured staffer selects).

    python -m pytest tests/test_agents.py tests/test_agents_staffing.py -q -p no:cacheprovider

## Run the example

    python examples/agents/demo.py

`examples/agents/` holds a synthetic `rules.json` (kinds research, build, review, triage; approver `founder` as a
role), a roster of one person and three agents (`requirements-engineer`, `test-engineer`, `reviewer`) and eight
labelled routing cases. The demo walks one request new, classified, an agent's claim refused, its self-approval
refused, a claim on a forced status refused, approval by the person; then refuses another agent's reassign, its claim
of a request routed elsewhere, its submit for someone else's claim, and the assignee's own accept; then doing, review,
done by the person; prints the Smith's rule
order of three jobs; writes a team sheet (a bad selection writes nothing); verifies the chain; anchors the head in
the ledger; then edits an event behind the triggers and shows `verify_log` reporting the broken event. Add
`--keep DIR` to keep the files.

The command line works on the same files:

    python -m atoms_os.agents --roster examples/agents/roster --rules examples/agents/rules.json add founder "Review the plan" "check it"
    python -m atoms_os.agents --rules examples/agents/rules.json eval examples/agents/routing_cases.json

Defaults: `ATOMS_AGENTS_DB` or `.atoms/agents.sqlite`, `ATOMS_AGENTS_ROSTER` or `.atoms/roster`,
`ATOMS_AGENTS_RULES` or `.atoms/rules.json`. The staff-number key comes from `ATOMS_STAFF_ID_KEY`, else a random key
in `.atoms/id_key`; keep it out of version control.

## Limitations

- No model runs here. The queue governs what agents may do; running an agent on a brief is the caller's job.
- Keyword routing is crude: ties go to the earlier kind (the example eval shows one such miss, 6 of 7). The eval
  cases are synthetic and small; rules tuned on the same cases score optimistically.
- The log is tamper-evident, not tamper-proof: anyone who can write the file can drop the triggers and rebuild the
  chain and its checkpoints. The incremental check does not re-read events below its last checkpoint, and events cut
  after the last checkpoint leave no trace in the file; run the full check and compare with an anchored head.
- The rules hold only as far as callers go through `act`. Anyone with write access to the SQLite file or the roster
  folder can change a status, a permission or a probation line directly; the approval gate reads the log, so a forced
  status alone does not let work start, but the log itself is only tamper-evident.
- A person who is a listed approver and also the assignee can accept their own work; with a single approver that is
  unavoidable. `attach` and `record_usage` do not check the roster.
- Request ids come from a row count, so they are unique only within one database. One SQLite file on one machine;
  keep it out of folders a sync client copies while open.
- Permissions are a fixed set of strings in the member file. There are no groups, no expiry, no delegation.
- Simplified from the system this was extracted from: no chat channel that turns mentions into requests, no web
  board, no presence or live-activity view, no training ladder or exams, no local-model triage runner, and staffing
  has no second-opinion rule or prompt hook.

## Next

- A triage runner: a local model proposes a kind for `triage` requests, code accepts it only if it is a real kind,
  and only after that model passed the routing eval above a set bar.
- Exams and promotion: frozen, hash-checked exams written by someone other than the trainee; probation ends on
  scored work and passed exams, and a role whose passed check later fails takes no new work.
- A read-only board over `record`, `standing`, `stalled` and `today`, and a chat channel whose mentions become
  requests that still wait for approval.
- Optional anchoring of the queue head on every state change, so the ledger carries the queue's history step by step.
