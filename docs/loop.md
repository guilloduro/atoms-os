# loop: how a design actually gets better

## The idea

The other modules keep numbers honest: who owns a limit (`record`, `claims`), which code produced a result
(`experiments`), what happened and in what order (`ledger`). None of them shows the loop in which a design improves.
That loop is short to state:

1. A person states a goal: an objective, constraints (each with an owner, a reason and a source), the design inputs
   and their ranges, the inputs that are fixed, and a budget of runs.
2. A pipeline of versioned analysis stages turns design inputs into physical outputs. Each stage is one method at
   one version, identified by a fingerprint of its source code.
3. A budgeted search proposes designs. The plan (how many runs go to mapping the space, to refining near the best,
   to confirming) is written down before anything runs.
4. Every run is judged by physical checks: did the solution converge, does it match a closed form where one exists,
   does it balance. A run that fails a check is excluded, with the reason. A run that passes the checks but breaks a
   constraint is infeasible, with the reason.
5. The best feasible design is released as a versioned artifact, with what changed since the previous release.
6. When an analysis method gets a newer release, every result computed on the older version is flagged stale. When
   a method is found to be defective, every result computed on it is suspect.

Agents can do most of this work: draft the goal, write the glue that calls each tool, run the search, read the
results. Two things stay with a person, and the code enforces it: approving the goal before anything runs, and
releasing a design or a method. Every way of running (`run_goal`, `rerun`, `evaluate`) checks the approval, the
approved goal, the budget and the design box, and a release judges the run again against the approved goal instead
of trusting its stored status. Approvers are declared names, not authenticated people (see Limitations).

## What is built and tested

`src/atoms_os/loop/`, standard library only (Python 3.11+). It reuses `atoms_os.ledger` for the event trail,
`atoms_os.claims` for the soft-versus-hard check on constraints and `atoms_os.experiments.issues` for suspect
results. It does not change those modules.

| file | what it does |
|---|---|
| `checks.py` | `Check(name, test, kind)`: a callable on the stage outputs, or one comparison in a tiny grammar (`"conv_change <= 0.005"`: an output name or a number, an operator, an output name or a number). Anything else is refused when the check is declared, and so is a check that cannot fail (`"mass == mass"`, a number that is not finite such as `1e400`). Nothing is passed to `eval`. A missing output or NaN fails the check, with the reason. |
| `stages.py` | `Stage`: name, method, semantic version, either `fn` (a Python callable, dict in, dict out) or `command` (a program that reads one JSON object on stdin and writes one on stdout: the glue pattern for external tools), inputs (`Var` for a goal input, `Wire("stage.output")`, or a literal), outputs with units, checks, optional `high_fidelity` overrides of literal inputs. The fingerprint is the sha256 of the method's source files (LF-normalised, stored by file name only) and of what else decides its behaviour: a command's arguments (files by name and content, other arguments as text; the program in `command[0]` is left out because its path differs per machine), a callable's qualified name and the values it closes over or takes as defaults, a `functools.partial`'s bound arguments. A callable that is not a plain function, or that depends on a value that cannot be written down as data, is refused when the stage is declared. `Pipeline` orders stages as a DAG and refuses cycles, dangling wires and unit mismatches on wires. |
| `goal.py` | `Goal`, `Constraint`, `DesignInput`. A constraint with no owner, reason or source, or of a kind other than requirement, recommendation or assumption, is refused when it is declared. `goal.check_pipeline(p)` refuses objectives or constraints that are not pipeline outputs, unit mismatches, and stage inputs the goal neither varies nor fixes. `goal.to_claims()` gives `atoms_os.claims.Claim` objects marked as hard constraints, so `claims.check` reports a recommendation or assumption used as a hard limit. `goal.digest()` is the sha256 of its canonical JSON. |
| `store.py` | `LoopProject(root, approvers=[...])`: the declared human approvers, goal files (written once), the goal lifecycle in the ledger, the stage cache and the run store. Approvers are declared once, before the first goal, as a ledger event; `project.json` is a copy, and a copy that differs from the ledger is refused. Lifecycle `draft -> approved -> running -> done / stopped`, replayed from the ledger: an event that is not a valid transition, or an approval by anyone but a declared human approver or of content other than the draft, does not count. Anyone may draft or stop; only a declared human approver may approve, and the approval is for the goal's exact sha256, so a goal file edited after approval cannot run. A goal name is used once: a done goal cannot be re-opened by drafting under its name again. `done` is refused without the limits of the conclusion. Every transition and every refused attempt is a ledger event. Runs, method releases, releases and the stage-result index are SQLite tables whose triggers refuse UPDATE and DELETE; a further trigger refuses to store an executed run past the approved budget. Each run is also a ledger event carrying the sha256 of its record; `run_problems(goal)` reports records that no longer match it. The cache is the run store itself: a stage result is served only from an intact run record that computed it, keyed by stage, method, fingerprint, resolved inputs and declared outputs. |
| `search.py` | `plan(goal, reserve)`: map (Latin hypercube over the design box, about 45 % of the usable budget), refine (Latin hypercube within +-25 % of each range around the best feasible design, clipped to the box), confirm (re-run the best feasible designs, with `high_fidelity` settings where a stage declares them), reserve (runs held back, for example for re-runs after a method release). Without any `high_fidelity` stage the confirm phase would only repeat cached results, so it is skipped and its runs go to the reserve; the plan says so. `run_goal` writes the plan to the ledger, with every stage's checks and their tests, then runs it. `evaluate` runs one design; it is refused unless the goal is running, the goal given is the approved goal, the design is inside the box, the pipeline fits the goal, no changed code runs under a released version, and the pipeline keeps every stage and check of the plan with the same test. A cache-only dry pass then decides whether the run is free; if it is not and the budget is used, it raises `BudgetExhausted` before anything runs. A constraint or objective with no value excludes the run. `rerun` runs an earlier design on a new pipeline, under the same rules. `best(goal, current_only=False)` returns the best feasible run; ties go to high fidelity, then the later run; `current_only` leaves out stale and suspect runs and runs that fail `judge_runs`. Seeded: the same seed and the same results give the same runs. |
| `releases.py` | `release_method(stage, ...)`: records a method version with its fingerprint; refuses a version that is not greater than the latest, and the same code under a new number. `check_methods` refuses to run changed code under an already-released version. `judge_runs(project, goal)`: judges runs again against the approved goal: record intact against the ledger, every stage and check of the plan present, passed and with the same test, every constraint recomputed from the stage outputs and met, objective equal to its stage output, design in the box, fixed inputs unchanged. `release(artifact, version, goal, run_no, include, ...)`: human approvers only; refuses infeasible or excluded runs, runs of a goal that is not running or done, runs that fail `judge_runs`, suspect runs, stale runs (unless `accept_stale` gives a reason) and versions not greater than the latest; the version check and the insert are one transaction; records the included inputs and the changes since the previous release (inputs, method versions, objective). `propose_release` is the agent's version: the same checks, written to the ledger as a proposal, no release made. `stale(runs)`: for a method that has releases, runs computed with an older version than the latest, with a version that was never released, or with code whose fingerprint differs from the release of its version. `suspect(runs, issues=..., bad_fingerprints=...)`: runs computed with code an `experiments` issues register lists as bad (by file content hash, through `issues.affected`) or whose method fingerprint is declared defective. The project's register, `<project>/.atoms/issues.json` (the `experiments` default), is always read; a further register given by path must exist. |
| `report.py` | `report(project, goal)`: Markdown read from the ledger and the run store: goal card with owners, reasons and sources, history, plan, runs table, excluded and infeasible runs with reasons, best current design (with a note when a better run is stale or suspect), limits of the conclusion, releases, method releases, stale and suspect runs. |
| `__main__.py` | `python -m atoms_os.loop status / runs / best / stale / report / release --project DIR`. `runs`, `best`, `report` and `release` need `--goal`; `release` needs `--run --artifact --version --include --actor --actor-type --reason` (a missing one is a usage error, exit 2) and takes `--issues FILE` for a further register. Everything is read-only except `release`, which needs a declared human approver. Exit status: 0 on success; 1 when a rule refused, `best` found no feasible run, or `stale` found stale or suspect runs (so it can fail a CI step); 2 on usage errors. Running a goal needs the pipeline, which is code, so it is started from Python. |
| `mcp_server.py` | stdio MCP server for agents: `loop_status`, `loop_runs`, `loop_draft_goal`, `loop_propose_release`. There is no tool to approve a goal or release anything, and every action through it is recorded as an agent action whatever the client claims. |

Tests: 99 in four files, all on `tmp_path`. `tests/test_loop.py` (53: check grammar, stage and pipeline refusals,
a command stage and a failing one, owner-less and reason-less constraints, goal and pipeline fit, claims findings,
agent and undeclared person cannot approve, nothing runs before approval, a goal edited after approval cannot run,
done needs limits, plan sums to the budget, Latin hypercube strata, the budget never exceeded over 3 seeds x 6
budget and reserve pairs while runs keep being requested, the database budget trigger, determinism by seed, cache
runs free and reported, feasibility decided by checks and constraints, release refusals and changes, agent
proposals, method releases, stale runs and re-runs, suspect runs from fingerprints and from an `experiments` issues
register, append-only tables, report contents). `tests/test_loop_review.py` (23, one per way an adversarial review
got around a rule: a cached result missing a newly declared output, `evaluate` on a draft goal or with a substituted
goal or a design outside the box, a forged run with no stage results, a pipeline that drops or loosens a check, a
release with a constraint not met, the project issue register ignored or a misspelt register path, a forged
approval event, approvers edited in `project.json` or declared after a goal, an edited run record, an edited
cached result, command arguments, closure values and partials missing from the fingerprint, a run on code that
differs from its released version, a done goal re-opened under its name, two concurrent releases, checks that
cannot fail, a confirm phase that only repeats the cache, a report showing a stale best run, MCP argument types,
CLI release without a reason). `tests/test_loop_physics.py` (19: the beam element against closed forms for tip load,
line load and both, the exact `q le^2 / 12` root-moment error and its 1/n^2 convergence, equilibrium, bare-beam
frequency against the closed form, tip-mass frequency against the Rayleigh estimate, method 1.0.0 against 1.1.0; and
that the checks can fail: a stiffness error breaking rigid-body rotation fails the moment balance, a load error
inside the FE method fails the separate hand check, the reported stress is the finer solve so its error is at most
half the convergence change, inverse iteration that does not converge raises, and the lightest feasible bracket by
closed forms quoted below). `tests/test_loop_cli.py` (4: CLI read commands, CLI release refused for an agent, the MCP
server, the demo end to end leaving `git status` unchanged).

    python -m pytest tests/test_loop*.py -q -p no:cacheprovider

## Run the example

`examples/loop/bracket/` is synthetic and textbook: size a solid rectangular aluminium cantilever bracket that
carries a sensor at its tip under a quasi-static load factor, minimizing its mass. All values are example values.

- `geometry` (callable): b, h, L, density -> area, second moment I, outer fibre distance, mass.
- `beam_fe` (command, JSON in and out): a 1D Euler-Bernoulli finite-element solver (`methods/fe_beam.py`, cubic
  Hermite elements, consistent loads) for the tip load and the bracket's own weight. It solves on n and 2n elements
  and reports the 2n results. Checks: convergence (tip deflection and maximum stress change by at most 0.5 % from n
  to 2n; the root-stress error of the reported 2n mesh is a third of that change, since it falls as 1/n^2),
  equilibrium (root shear and root moment recovered from the solution balance the applied loads; the moment balance
  catches a stiffness matrix that breaks the beam's rigid-body rotation, neither catches a wrong E I or a wrong load,
  because the cantilever is statically determinate). Version 1.0.0 uses 2 and 4 elements: the deflection is exact at
  the nodes, but the root moment from the bracket's weight is under-resolved by `q le^2 / 12`, so heavy designs fail
  the convergence check. Version 1.1.0 refines the mesh until it converges.
- `modal` (callable): first natural frequency with the sensor as a tip mass, by finite elements (inverse
  iteration). Checks: the bare beam against `1.875104^2 / (2 pi) sqrt(E I / (rho A L^4))` within 1 %, the tip-mass
  result against the Rayleigh estimate with an effective beam mass of 0.2357 m within 2 %. The closed forms are
  standard textbook results; the book pages were not checked.
- `hand_check` (callable, `methods/hand_check.py`): the independent verification. It does not import the FE code or
  the geometry stage; it recomputes the section properties and the loads from the design inputs, then the closed
  forms `P L^3 / (3 E I) + q L^4 / (8 E I)` and `(P L + q L^2 / 2) c / I`, and compares them with `beam_fe`'s
  deflection and stress. Checks: both within 1 %. A unit slip or a wrong load inside `beam_fe` fails here (a test
  sets standard gravity 10 times too low inside `beam_fe` and sees it).

Goal: minimize mass; max stress <= 276 / 1.5 MPa (owner structures-engineer, example material data), tip deflection
<= 1.5 mm (owner lead-engineer, alignment of a mounted sensor, example), f1 >= 35 Hz (kind recommendation, source
"Launcher A user guide (example)"); b in 6..20 mm, h in 8..30 mm; budget 24 runs.

    python examples/loop/bracket/demo.py                      # temporary folder, removed afterwards
    python examples/loop/bracket/demo.py --workdir some/dir   # keep the project and REPORT.md

Output, shortened:

```
[ 2] agent approves its own goal: REFUSED (sizing-agent is an agent: only a declared human approver can approve a goal)
[ 2] agent runs the unapproved goal: REFUSED (goal bracket-mass is draft: nothing runs before a human approves the goal)
[ 5] plan: map 10, refine 10, confirm 3, reserve 1 (budget 24, seed 7)
[ 6] runs: 23 executed, 0 from cache only
[ 7] 16 runs excluded or infeasible:
      run  1 excluded: fails convergence check beam_fe.converged (conv_change = 0.005507; needs conv_change <= 0.005)
      run  3 infeasible: violates beam_fe.tip_deflection <= 1.5 mm (actual 3.509 mm, requirement, owner lead-engineer)
[ 8] best: run 21 (confirm, high fidelity) b = 9.51 mm, h = 20.31 mm, mass 0.1304 kg
      hand check: mass 0.1304 kg, deflection 1.226 mm (FE 1.226), root stress 42.4 MPa (FE 42.4), f1 Rayleigh 64.7 Hz (FE 64.7): agrees (1 % on deflection and stress, 2 % on f1)
[ 9] claims checker on the goal: 1 finding(s)
      soft_used_as_hard: modal.f1 >= 35 Hz (recommendation, Launcher A user guide (example))
[10] released bracket 1.0.0 from run 21: first release
[12] stale: 23 runs, e.g. run 1: newer method released: beam_fe 1.0.0 -> 1.1.0
[12] release of a stale run: REFUSED (...)
[13] re-run of run 21 on beam_fe 1.1.0 -> run 24 ok: stress 42.38 MPa on 32 elements, cache hits: geometry, modal, hand_check
[14] released bracket 1.0.1 from run 24: method beam_fe 1.0.0 -> 1.1.0
[16] ledger verify: OK (38 events)
```

The demo's hand check recomputes mass, tip deflection, root stress and the Rayleigh frequency from closed forms,
outside the FE code path, and the demo fails (exit status 1) if they disagree; the `hand_check` stage does the same
for deflection and stress on every run. The re-run reuses the cached geometry, modal and hand-check results (their
code and inputs did not change: on a converged mesh beam_fe 1.1.0 gives the same numbers as the high-fidelity 1.0.0
run) and spends one run, the reserve, on the new beam method.

The search is deliberately naive: 24 runs found 0.130 kg; a grid check of the same closed forms (b in 0.01 mm
steps, h by bisection on the deflection limit; `test_lightest_feasible_bracket_by_closed_forms_matches_the_doc` in
`tests/test_loop_physics.py`) puts the lightest feasible design at b = 6 mm, h = 21.93 mm, 0.0888 kg (deflection
1.50 mm, the active constraint), on the lower bound of b. The demo states why that design
would not be trusted anyway: lateral-torsional buckling and weak-axis bending are not modelled, and they matter most
for a thin, tall section. These are among the limits of the conclusion the goal must state before it is done.

## How it relates to other work

The README's analogy table compares refused writes and human-only merges to Foundry action types with submission
criteria. Approving a goal and releasing a design play the same part here: the criteria (declared human approver,
feasible run that holds up against the approved goal, version increase, not stale, not suspect) are code, and an
agent can only stage a proposal for a person to apply. As in the README, this is an analogy to help place the
module, not a claim of equivalence. Multidisciplinary design optimisation frameworks such as OpenMDAO solve
the search and coupling problems far better; this module is about the governance around the loop, and its search is
a placeholder that any optimiser could replace.

## Limitations

- In-process runner: stages run one after another on the local machine. No job queue, no cloud runners, no parallel
  runs, no retry.
- The search is naive: Latin hypercube, one shrink step, confirm. No surrogate model, no gradient, no handling of
  constraints beyond rejection. Its value is that the budget, the plan and every run are recorded and checked.
- Approvers are declared names, not authenticated identities, as in `record` and `agents`. The code refuses an
  approval by an agent, by an undeclared name, or of content other than the draft, whether it comes through the API
  or as a ledger event written directly; it refuses approvers edited in `project.json` and approvers declared after
  the first goal. It does not stop a program that declares itself `human` under an approver's name, through the
  Python API, the CLI or a ledger event written directly; the MCP server never lets an agent do so. If no approvers
  were declared, the first declaration (before any goal) is accepted from whoever makes it.
- Records are checked, not locked: anyone who can write the files can drop the triggers and edit the tables. An
  edited run record no longer matches the sha256 its ledger event carries, so it is reported, refused at release and
  never served from the cache. The ledger itself is hash-chained (`ledger.verify`); rewriting the whole chain
  consistently is only caught against an anchor kept elsewhere (`ledger.verify(expected_head=...)`).
- Fingerprints cover the files a stage names (its callable's file, the files its command names, plus `sources`),
  the command's other arguments, and the values a callable closes over or takes as defaults. A method that reads
  other files, uses module-level values from another module, or calls an installed program whose version changes
  (including the program in `command[0]`) is not covered unless those files are listed. A command argument that is
  a machine-specific path makes the fingerprint machine-specific. The cache trusts the fingerprint, the resolved
  inputs and the declared outputs; it does not see anything else.
- Checks given as callables are compared with the plan by name only, not by content; expression checks are compared
  by their exact text.
- Constraints are compared in the unit the stage reports; units are matched as strings, not converted.
- Stale is judged for methods that have releases: an older version, a version never released, or code that differs
  from the release of its version. A method with no release at all is never stale. Running an unreleased version of
  a released method is allowed (to develop it); its runs are stale until the version is released with that code.
- One SQLite file and one ledger per project folder, one writer at a time. The ledger path is
  `<project>/.atoms/ledger.sqlite`; the `ATOMS_LEDGER_DB` environment variable is not used here.
- A goal that is done or stopped cannot run again; re-opening it means drafting a new goal under a new name.
- Releasing the same run again under a new version is allowed; the change list then says "no change in inputs,
  methods or objective".
- No UI. The report is Markdown.

## Next

- Feed the run verdicts into `record`, so a requirement's pass or fail is read from the latest current run, and
  into `claims`, so a constraint and the same number in a needs file are checked against each other.
- Record each goal as an `experiments` plan and record, so the loop and the evidence store share one history.
- A pluggable search (any ask-tell optimiser behind the same budget gate) and a job runner behind the same stage
  interface.
- Authenticated approvers, shared with `record` and `agents`.
