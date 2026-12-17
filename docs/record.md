# record: the system of record for an engineering program

## The idea

A hardware program is a web of facts that depend on each other: an objective gives rise to requirements, a
requirement is met by parts and verified by tests, a part comes from a supplier, takes weeks to arrive and waits
on an open decision. When those facts live in spreadsheets, slides and chat, nobody can answer simple questions
with confidence: what does this change touch, which open question is actually on the critical path, which
requirement has no test, who set this number and why.

This module keeps those facts as typed items joined by typed links, checked against an ontology that is itself
data. The ontology says which object types exist, what fields they hold, which links may join which types, and
which rules hold. Anything that does not fit is refused at write time, with every reason listed. One rule matters
more than the rest: a requirement cannot carry a number until it has a named owner and a reason. Every write
records who made it (a human or an agent) and why, in a hash-chained log. Agents cannot write the baseline
directly; they work on branches, and only a person merges, applying exactly the diff they reviewed, and only when
the result is still clean.

The shape is analogous to the object types, link types and actions of an ontology platform such as Palantir
Foundry's Ontology: object types here are the ontology's `objects`, link types are its `links`, and the edit
operations on a branch (`create`, `update`, `delete`, `link`, `unlink`) play the part of actions. It is not
equivalent: there are no permissions model, no typed action parameters, no object views and no scale-out
storage. It is a small, readable core that runs anywhere Python and SQLite run.

## What is built and tested

`src/atoms_os/record/`, standard library only (Python 3.11+, `sqlite3`, `fractions`).

| file | what it does |
|---|---|
| `ontology.py` | `Ontology.from_dict()` / `Ontology.load()` check the ontology itself (every type a link names exists, field types and enum values are known, `requires_with` names declared fields). `check_item()`, `check_link()` and `validate()` (a whole bundle: duplicate ids, dangling or self links, duplicate links, disallowed endpoints, cycles in `acyclic` link types, missing link properties) return plain-English errors. `RecordRefused` carries them all. |
| `program.py` | A starter ontology for a hardware program: Program, Objective, Requirement, Decision, Subsystem, Part, Organization, Milestone, Test, and eleven link types. A requirement's `limit` requires `owner`, `owner_kind` (human or agent) and `reason`; a part's `lead_time` requires `lead_evidence`; `blocked_by` links require a reason and a basis. |
| `store.py` | `ItemStore`: items, values and links in SQLite. Every write is checked against the stored ontology and logged with actor, actor type and reason in the same transaction. Item, link, bundle and ontology writes with `actor_type="agent"` are refused: agents go through branches. The change log is append-only (SQLite triggers) and hash-chained: each record's SHA-256 covers the canonical JSON list of its fields and the previous hash, so field boundaries, `None` and `""` cannot be confused; `verify_log()` reports the first altered record. Ids are generated per type and never reused. `load_bundle()` checks a whole JSON bundle first and writes all of it or nothing. Replacing the ontology is refused if stored data would not fit, and is logged. |
| `units.py` | Exact conversion over a table of defined SI factors using `Fraction`; converting between kinds (mass to time) is refused. Quantities and limits in the ontology may declare a kind. |
| `impact.py` | A deterministic breadth-first walk of everything a change reaches, with the path and the link that carried it. Direction is declared per link type in the ontology; `impact_fields` restricts a link to some fields (a mass change rolls up an assembly, a lead-time change does not). `impact_of_branch()` walks a branch's diff, including removed items and links. |
| `branches.py` | A branch is an ordered list of operations, replayed on an in-memory copy of the baseline; proposals are checked on that copy before they are stored. `diff()` shows the change and returns a `digest` of the branch, its base and every operation with its author. Merge: humans only, with a reason and `reviewed=<digest>`; refused if the branch changed since that diff, on conflict (the baseline changed an item the branch touches) until `update_from_base()`, or if the result fails the full ontology check. All of it runs in one transaction, so nothing lands unless everything does; each operation is logged with its original author. Each merge writes a baseline record with a snapshot, the reviewed digest and the inverse operations; `revert_baseline()` opens a new branch with them. `branches`, `branch_ops`, `branch_events` and `baselines` are append-only (SQLite triggers); a branch's status and base are appended events. Baseline records are hash-chained and each hash is copied into the merge's change-log record; `verify_baselines()` checks both. |
| `queries.py` | Bottleneck queries in plain Python (one uses a recursive SQL walk up nested assemblies): open questions blocking long-lead parts ranked by slack, longest leads, requirements to be verified by test with no test, suppliers spanning several subsystems, parts with no real supplier, limits owned by an agent, limits under question. |
| `__main__.py` | `python -m atoms_os.record check | load | verify | hunt`. `check` validates a JSON bundle and exits 1 on any error, for CI. |

Tests: 72, in `tests/test_record_ontology.py` (29), `tests/test_record_store.py` (18) and
`tests/test_record_branches.py` (25), using in-memory stores and `tmp_path` only.

```
python -m pytest tests/test_record_ontology.py tests/test_record_store.py tests/test_record_branches.py -q -p no:cacheprovider
```

## Run the example

`examples/record/drone_program.json` is a synthetic delivery-drone program (26 items, 39 links; every name,
number and organisation is invented). `demo.py` loads it into an in-memory store and writes nothing to disk.

```
python examples/record/demo.py
```

It shows five refusals (a payload limit with no owner or reason, a mass in minutes, a `blocked_by` link with no
reason, a `part_of` loop, an agent editing the baseline directly), an agent's branch that raises the endurance
limit and the four items that change reaches, the agent's merge refused and a person's merge, with the digest
of the diff they reviewed, accepted, a mass change on one arm rolling up through the frame to the airframe, and
the bottleneck findings. An excerpt:

```
  impact: 4 items reached
    PRT-02  Part         via REQ-01 -> PRT-02   (PRT-02 addresses REQ-01)
    REQ-03  Requirement  via REQ-01 -> REQ-03   (REQ-03 derives_from REQ-01)
    TST-01  Test         via REQ-01 -> TST-01   (TST-01 verifies REQ-01)
    PRT-01  Part         via REQ-01 -> REQ-03 -> PRT-01   (PRT-01 addresses REQ-03)
...
== questions_to_close_first (2) ==
  milestone=MS-01 | question=REQ-04 | question_name=Gust tolerance | slack_wk=-1.1 | blocks=['PRT-02 (14.0 wk lead)']
  milestone=MS-01 | question=DEC-01 | question_name=Battery cell chemistry | slack_wk=2.9 | blocks=['PRT-01 (10.0 wk lead)']
```

To keep a store on disk: `python -m atoms_os.record load examples/record/drone_program.json --actor you
--actor-type human --reason "first load"` (default database `.atoms/record.sqlite`, or `--db`, or the
environment variable `ATOMS_RECORD_DB`), then `python -m atoms_os.record hunt`. `load` writes the baseline, so
it is refused for `--actor-type agent`.

A merge from code:

```python
from atoms_os.record.branches import diff, merge, open_branch, propose

br = open_branch(store, "Endurance 30 -> 35 min", actor="sizing-agent", actor_type="agent")
propose(store, br, "update", {"id": "REQ-01", "values": {...}}, actor="sizing-agent", actor_type="agent")
d = diff(store, br)                      # what the person reviews
merge(store, br, actor="systems-lead", actor_type="human", reason="accepted at design review",
      reviewed=d["digest"])              # refused if the branch changed after d was read
```

## Limitations

- The actor is a declared name, not an authenticated identity. "Agents cannot write the baseline" and "only a
  human can merge" hold for callers that state their type honestly; an agent that declares itself `human`, or
  any code that opens the SQLite file and writes SQL, is not stopped. Enforcing it needs an authentication layer
  in front of the store.
- The change log and the baseline records are tamper-evident, not tamper-proof: someone with write access to the
  file can drop the triggers and rebuild the chains, and deleting records from the end of the change log leaves
  a valid, shorter chain. Publishing the head hashes elsewhere would close that gap; it is not done here.
- Branch proposals are stored in `branch_ops`, not in the hash-chained change log. Editing them through raw SQL
  before a review is not detected; after a review it changes the digest, so the merge is refused.
- The review digest pins the branch, not the rest of the baseline: an unrelated baseline change between review
  and merge does not refuse the merge (a change to an item the branch touches does, as a conflict).
- One SQLite file, one writer at a time. Every branch read replays all of its operations on a full in-memory
  copy, and the impact walk scans all links per step: fine for thousands of items, not tuned beyond that.
- Deleting an item cannot be reverted automatically yet; a baseline that contains a delete is marked
  not revertible.
- The rules check presence and form, not truth: an `owner` must be named, but nothing checks that the person
  exists or agreed. Limits are stored, not compared against results here.
- Changing the ontology never migrates data; a new ontology is refused until the data fits it.
- The bottleneck queries read the starter ontology's type and link names. Slack ignores integration and test
  time, so real slack is smaller.
- Costs are plain numbers; currencies are not modelled.

## Next

- Verdicts from runs: a requirement's pass or fail read only from the latest recorded run (see `experiments`),
  marked stale when the limit or an input that run used changes, reached by the same impact walk.
- Actions as declared, typed commands in the ontology, each with the roles allowed to run it, and an
  authenticated door (HTTP or MCP) so agents use exactly the same branch rules as people.
- Revert of deletes, and a storage backend for several concurrent writers behind the same `ItemStore` interface.
