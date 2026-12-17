# atoms-os

**An open, minimal operating system for engineering physical hardware with AI agents.**

Status: v0.1, early. This is the first public slice of an idea that will evolve. The code is small, tested and
runs from a fresh clone; the idea is bigger than the code. Read [docs/IDEA.md](docs/IDEA.md) for the why.

## The idea in one paragraph

A hardware program runs on numbers (a frequency, a mass, a lead time), and every number came from somewhere. When
AI agents do a large share of the engineering, those numbers multiply faster than anyone can trace them. atoms-os
treats the program as one connected, append-only record: every number has an owner, a unit and a source; every
run is a recorded experiment tied to the exact code that produced it; conflicts between what different files say
are found by plain code, not by luck; and agents write while deterministic code decides what they may do.

## Principles

- Language models write; deterministic code decides.
- A rule written in Markdown is not an implemented gate. Rules that matter are code that refuses, with a test.
- A requirement cannot carry a number until it has a named owner and a reason.
- Every run is a recorded experiment. A physics bug found in the engine marks every result computed on it suspect.
- History is append-only and hash-chained. Corrections are new entries.
- The model is the code, and the picture is read from the code.
- Question every requirement, delete, simplify, accelerate, automate, in that order.

## Modules

Each module works on its own. Standard library only, except `modelgraph`.

| Module | What it does | Docs | Try it |
|---|---|---|---|
| `ledger` | Append-only, hash-chained SQLite event log. Edits through SQL are refused; edits behind the database's back are detected. | [ledger](docs/ledger.md) | `python examples/ledger/demo.py` |
| `gates` | Hooks for the agent harness (Claude Code) and git that enforce operating rules in code: rules injected on every prompt, a race-safe cap on concurrent subagents, privacy-first activity telemetry, every push traced. | [gates](docs/gates.md) | `python examples/gates/demo.py` |
| `claims` | Every stated value becomes a claim (quantity, value, unit, conditions, owner, source, kind). A deterministic checker finds the "unknown knowns": conflicts, recommendations used as hard gates, missing owners, decisions that never reached the tools. Includes an MCP server for agents. | [claims](docs/claims.md) | `python -m atoms_os.claims.conflicts examples/claims/bracket-project` |
| `experiments` | Plan before you run; `record()` refuses unplanned runs, silent hypothesis changes and results without units; provenance (git commit and sha256 of every imported engine file) is stamped automatically. Engine defects, filed by content hash, mark old results SUSPECT until re-run. | [experiments](docs/experiments.md) | `python examples/experiments/heater/demo.py` |
| `agents` | A request queue where models write and code decides: fixed state machine, nothing is claimed before a named human approves, routing rules as versioned data, work ordered by Smith's rule, hash-chained log, members as Markdown files. | [agents](docs/agents.md) | `python examples/agents/demo.py` |
| `record` | The system of record: typed items and links checked against an ontology on write, a change log that says who (human or agent) and why, branches that only a person can merge, an impact walk, and bottleneck queries. | [record](docs/record.md) | `python examples/record/demo.py` |
| `modelgraph` | A first-principles system model: one Python function is one physical quantity, with its unit, equation and source. Built on Apache Hamilton. A local viewer draws the graph from the running code, with method choices, sweeps with Pareto fronts, and receipts for external tools. | [modelgraph](docs/modelgraph.md) | `python examples/modelgraph/run_headless.py` |
| `loop` | The engineering loop, on top of the other modules: a goal (objective, constraints with owners and reasons, design ranges, run budget) that only a declared person can approve; a pipeline of versioned stages (Python or JSON-in/JSON-out programs) with physical checks; a seeded search within the budget (map, refine, confirm); release of the best feasible design; stale or suspect flags when a method changes. Agents draft and propose; a person approves and releases. | [loop](docs/loop.md) | `python examples/loop/bracket/demo.py` |

## Quick start

```bash
git clone https://github.com/guilloduro/atoms-os
cd atoms-os
python -m pip install -e ".[modelgraph,dev]"
python -m pytest -q
python examples/record/demo.py
python -m atoms_os.modelgraph examples/modelgraph/demo_satellite   # opens a local viewer
python examples/loop/bracket/demo.py   # goal -> approved -> search -> checks -> release -> stale
```

Python 3.11 or newer. `git` on PATH for the experiments and push-trace tests. All examples use synthetic data
labelled as example values. Runtime data goes to `.atoms/` in your working folder, which this repository ignores;
[docs/experiments.md](docs/experiments.md) says which record files a project using `experiments` should commit.

## How it relates to other work

The closest analogue is the ontology-plus-agents pattern of data-integration platforms. The mapping below is an
analogy to help a reader place the modules, not a claim of equivalence.

| atoms-os | Analogous concept |
|---|---|
| `record` item and link types, checked on write | Palantir Foundry Ontology object types and link types |
| refused writes, owner-and-reason rule, human-only merge | Foundry action types with submission criteria |
| `modelgraph` blocks | Foundry Functions over ontology objects |
| `ledger`, experiment provenance, impact walk | Data lineage and audit |
| `agents` queue with human approval | AIP agents with staged edits for human review |
| `experiments` plan, hypotheses, refusal rules | AIP Evals; MLflow-style experiment tracking |
| `loop` goal approval, run budget, release refusals | Foundry action types with submission criteria, applied to a design search |

Other tools in this space: Flow Engineering and Dalus (commercial requirements and model-based systems
engineering platforms), Valispace (requirements traceability), Nominal (hardware test data), autonomous engineering agents that run
simulation loops in the cloud (for example Vertical), OpenMDAO
(multidisciplinary design optimisation), and Apache Hamilton, which `modelgraph` is built on. atoms-os differs in
being small, open and physics-first, with the governance rules written as tested code.

## Roadmap

This will evolve. Next, roughly in order:

1. One ledger underneath everything: the agents queue, the record change log, claims check runs and experiment
   records all writing to `atoms_os.ledger`, with external anchoring of the chain head.
2. Claims fed from the record and the model graph automatically, so a number in a requirement, a model input and a
   test limit are checked against each other on every change.
3. Nested architectures: options at system level, sub-architectures inside each block, parameters inside a chosen
   architecture, each with a scorecard (requirements as a pass/fail gate first, then the Pareto front).
4. A shared server with real identities, so "only a person can merge" is enforced by authentication rather than
   by a declared actor type; PostgreSQL once many agents write at once.
5. Real solvers as `loop` stages (meshing, CFD, FEA) on remote runners, and a better optimiser than the current
   map-refine-confirm search.
6. One viewer over the record, the ledger, the model graph and the loop's runs.

## What is not here

The product-specific engines, designs and data from the work these modules came from stay private. Every example
in this repository is synthetic.

## License

Apache-2.0. See [LICENSE](LICENSE).
