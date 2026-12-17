# claims: engineering claims and a deterministic conflict checker

## The idea

Unknown knowns are the most dangerous kind of error: the answer is already somewhere in your own files, so
nobody looks. A launcher guide recommends a frequency, someone copies it into a sizing script as a hard limit,
the lead engineer later decides it does not bind, and the script keeps rejecting good designs. Every fact
needed to see the problem exists; it is spread across a requirements file, a tool's config and a decision
nobody propagated.

This module makes those facts comparable. Each stated value becomes a claim: one quantity, one value and unit,
the conditions it applies to, an owner, a source, a kind (requirement, recommendation, assumption or design
choice) and, if a tool consumes it, how. A checker with fixed rules and no model calls reads every claim a
project states, including the copies tools keep, and reports where they disagree. The same inputs always give
the same findings, so the check can run in CI and an agent can be asked to explain a finding but not to
decide it.

## What is built and tested

`src/atoms_os/claims/`, standard library only (Python 3.11+, `tomllib`).

| file | what it does |
|---|---|
| `model.py` | `Claim` (frozen dataclass) and `load_needs()`, which reads `needs/*.toml` and refuses incomplete entries (missing field, unknown kind, non-numeric value) instead of filling gaps. `kind_from_text()` reads the kind from a source's own wording. |
| `adapters.py` | Registry of adapters that translate files tools already write into claims: `register_adapter()`, `get_adapter()`, plus lookup through the entry-point group `atoms_os.claims.adapters`. Ships one example adapter, `example_sizer_json`, for the JSON design file of a hypothetical sizing tool. |
| `conflicts.py` | `check()` with the rules below; `load_project()`; `run()` / `main()`, which print findings and append one `check_run` event to `<project>/events.jsonl`. `main()` exits 1 when there is at least one finding and 0 when there is none; `--no-fail` always exits 0. |
| `mcp_server.py` | stdio MCP server (JSON-RPC 2.0) with three tools: `requirements_list`, `requirements_check`, `requirements_propose`. |

Rules of `check()`:

| rule | fires when |
|---|---|
| `value_conflict` | same quantity, same conditions, same unit, different value or operator |
| `unit_mismatch` | same quantity and conditions in different units (reported for a person; no conversion is guessed) |
| `soft_used_as_hard` | a recommendation or assumption that a tool uses as a gate |
| `no_owner` | the claim has no owner (a role or person who can be asked why) |
| `no_source` | the claim has no source |
| `overruled_but_used` | the owner set `binding = false` on a need, but a tool still uses the same quantity under the same conditions |

Conditions are compared as sets of comma-separated words, ignoring case, order and spacing. Different
conditions mean different claims: a 35 Hz minimum for a secondary-structure mode and a 20 Hz minimum for the
primary mode are not a conflict.

Each `check_run` event records the UTC time, the code version (package version, sha256 of the module's
source files, and the git commit when the module is tracked in a git checkout), the sha256 of every input
file (paths relative to the project), the claim count, counts per rule and the findings. The checker never
edits its inputs.

The command line exits 1 when there is at least one finding and 0 when there is none (2 for a usage error),
so it can fail a CI step. Add `--no-fail` to record and print the findings but always exit 0.

The MCP server lets an agent read needs, run the checker, and propose a change. A proposal is a new file
`requirements/changes/RC-<id>.json` that records the sha256 of each baseline needs file it was made against,
plus one line in `requirements/events.jsonl`. The server never writes to `needs/`; a person accepts a proposal
by editing the needs file. The server reports `atoms_os.__version__` as its `serverInfo.version`.

Tests: 48, in `tests/test_claims.py` (34) and `tests/test_claims_mcp.py` (14), all using temporary folders only.

```
python -m pytest tests/test_claims.py tests/test_claims_mcp.py -q -p no:cacheprovider
```

## Run the example

`examples/claims/bracket-project/` is a synthetic small-satellite bracket (all numbers are example values,
the launchers are fictional, owners are roles). From the repository root:

```
python -m atoms_os.claims.conflicts examples/claims/bracket-project
```

Output (3 findings from 6 claims; the command exits 1 because there are findings):

```
{"rule": "no_owner", "quantity": "min_wall_thickness", "claims": ["N-004"]}
{"rule": "soft_used_as_hard", "quantity": "first_natural_frequency", "claims": ["design.json:f1_min_Hz"], ...}
{"rule": "overruled_but_used", "quantity": "bracket_mass", "claims": ["N-003", "design.json:mass_max_kg"], ...}
6 claims, 3 findings -> examples/claims/bracket-project/events.jsonl
```

The 35 Hz recommendation (secondary structure, Launcher A) and the 20 Hz requirement (primary longitudinal
mode, Launcher B) are not reported as a conflict, because their conditions differ. The example's README
explains each finding.

To use it from an agent, register the server with your MCP client:

```
python -m atoms_os.claims.mcp_server --project examples/claims/bracket-project
```

## Project layout the checker reads

```
<project>/
  needs/*.toml        [[need]] tables: id, quantity, applies_to, op, value, unit, kind, owner, source
                      optional: statement, used_as, binding, decision (other keys are ignored)
  claims.toml         optional: [[adapter]] name = "...", path = "..." for tool files to read
  events.jsonl        appended by each check run
  requirements/       written only by the MCP server's proposals
```

Extra tool files can be passed on the command line: `--adapter NAME=PATH` (repeatable). `--events FILE` writes
the event somewhere other than the project folder.

## Limitations

- "No number without an owner" is a finding here, not a refusal. A needs entry with an empty owner loads and is
  reported as `no_owner`; nothing stops a tool from using it. A hard gate (refusing a numeric limit until it has
  an owner and a reason) is not part of this module.
- Claims are compared only when quantity names and condition words match exactly after normalisation. Two
  files that name the same quantity differently are not linked; there is no synonym table or unit conversion.
- `value_conflict` reports any difference in value or operator. It does not judge whether one limit implies
  another (for example `>= 40` already satisfies `>= 35`); a person decides.
- The example adapter's mapping (which keys a tool gates on, under which conditions) is written by hand. In a
  real project that mapping comes from reading the tool's code, and it can go stale.
- The MCP server has no authentication and trusts the `actor` field it is given. Proposals are not merged by
  the server; accepting one is a manual edit.
- The check-run events file (`<project>/events.jsonl`) and the MCP proposal files and log
  (`requirements/changes/*.json`, `requirements/events.jsonl`) are plain JSON lines and JSON files. They are not
  hash-chained: anyone with write access can edit or delete a line and nothing here will notice. Moving them
  onto `atoms_os.ledger` is the next step.

## Next

- Options and evidence as claims: a design option that creates new needs below it, and run results that state
  what a design actually achieves, checked against the needs they serve.
- A refusing mode: reject a numeric limit without an owner and a reason, for projects that want the rule
  enforced rather than reported.
- Record check runs and change proposals in the hash-chained `atoms_os.ledger` instead of plain JSON lines.
- More adapters (spreadsheets, CAD parameter tables, simulation input decks), shipped as separate packages.
