# atoms_os.experiments

Every run is a recorded experiment, and a defect found in the engine marks every result it touched.

## The idea

A number from a simulation is only evidence if you can say what question it answered, what was expected before it
ran, which exact code produced it, and whether that code was later found to be wrong. In practice these facts live in
people's heads, chat threads and file names, and they are lost within weeks. This module makes them part of the
record, and makes the rules about them run as code rather than as a convention someone has to remember.

An experiment has a lifecycle. It is planned before it runs (question, why, who asked, hypotheses each with the
number that will decide it, method). It is recorded after it runs, and the recorder refuses anything that breaks the
rules: no plan, a hypothesis that quietly changed (including by planning again after the result), a result without a
unit or without the run it came from, code that was not committed. It also says whether the plan is older than the
run files, and writes "Written before the run" only when it is. The recorder stamps provenance itself, including the
content hash of every engine file the process imported. When an experiment later shows that the engine itself is
physically wrong, the defect is filed with the hashes of the bad file versions, and every stored result computed on
those versions is labelled suspect until it is re-run on a fixed version.

## What is built and tested

79 tests (`tests/test_experiments_*.py`), all passing, standard library only, Python 3.11+.

| Piece | File | What it does |
|---|---|---|
| plan / record | `experiment.py` | `plan(card)` stores the expectation as a 'planned' record with the time it was stored. `record(card)` refuses: unplanned runs (unless `exploratory` with a reason), a hypothesis or hypothesis list that differs from any plan stored for the slug, the first one included (unless `hypothesis_changed` says why; the report then quotes the first plan), results that are not numbers with a unit or that do not name an existing run, missing run or code files, modified or untracked code named in `using`, and projects with no git commit. It compares the first plan's time with the modification time of the earliest run file (1 s tolerance for file-system timestamp resolution) and stores the answer as `planning.before_run`; the report says "Written before the run" only when it is true, and "Planned AFTER the run" with both times when it is false. It does not refuse a plan that came after the run. It stamps commit, branch, dirty files, sha256 and git blob of every file in `using` and of every engine module found in `sys.modules`, Python and library versions, and external tool inputs. It writes `EXPERIMENT.md` and `experiment.json`. |
| Evidence store | `archive.py` | SQLite with UPDATE/DELETE triggers on every table (append-only). A record's fingerprint is the sha256 of one canonical JSON list of its kind, label, variant, outcome, origin, payload and provenance text, and its metrics, claims and attached files (each sorted, so the order they are given in does not matter); the storage time is not included. Its id is the sha256 of `[fingerprint, superseded id or null]`. Adding the same record twice is idempotent and a new version supersedes the old one, which stays. `latest_records` view. Attached files go to `objects/<sha256>` with exclusive creation; `verify()` re-hashes them. |
| Record files | `records.py` | Each record is also one JSON file, `records/<id[:2]>/<id>.json`, written in the same transaction (a failed write rolls the record back). Git can merge these; `rebuild()` recreates the database from them exactly; `check()` recomputes each file's fingerprint from its content and its id from the fingerprint, and reports edited, damaged, unfingerprinted or looping records; `rebuild()` and the import of pulled files refuse a file that fails this check. `from_git()` reads them from a commit without checking out. |
| Engine issues | `issues.py` | Register `issues.json`: id, title, status, what is wrong, the physics, effect, files, found_by, fix commit and time, bad versions by content hash (LF and CRLF forms). `affected()` and `scan()` label records computed on a bad version; the experiment that found the issue is exempt. Records without fingerprints fall back to optional scope rules. |
| Pre-registration | `preregister.py` | `PLAN.json` plus an append-only log of stamps (slug, UTC time, sha256 of PLAN.json, hypothesis); `check()` reports whether PLAN.json is the file that was logged and whether it was registered before the earliest run file's modification time. Each factor level carries an evidence status (OPENED, SEARCH-SUMMARY, ASSUMED, MEASURED, ...). A pre-registered plan also satisfies `record()`'s planning rule: the card's hypothesis must equal (whitespace aside) the hypothesis of every registration of the slug (registering again does not hide a change), or give `hypothesis_changed`, and the first registration's time is compared with the run files as for a plan record. |
| Commit gate | `gate.py` | Pre-commit check: staged run data (data suffix, in a run folder or a folder with three or more data files in git's index) blocks the commit unless the sha256 of the staged blob, the bytes the commit will contain, is in the evidence store (as an attached file or a hashed manifest entry). When git converts a file on staging (line endings, clean filters), it passes only if its working-tree bytes are recorded and `git hash-object` of them gives exactly the staged blob. Manifest entries without a sha256 do not count. `install()` writes the hook, and refuses (returns `(False, message)` with the line to add by hand) when `core.hooksPath` is set or a pre-commit hook it did not write exists. |
| Configuration | `project.py` | Project root, evidence home (`.atoms/` by default, or `ATOMS_ROOT` / `ATOMS_HOME`), which top-level packages count as the engine, libraries to stamp, record kinds, experiment kinds, id patterns for requirement and system links, required card fields, issue id pattern. |
| CLI | `__main__.py` | `python -m atoms_os.experiments scan | check-issues | check-records | rebuild | gate | install-gate` |

What to commit in a project that uses it: `.atoms/records/`, `.atoms/experiments/`, `.atoms/issues.json`. What not
to commit: `.atoms/evidence.sqlite` (rebuildable) and `.atoms/objects/` (large; keep them in a shared folder).

## Run the example

```
python examples/experiments/heater/demo.py            # in a temporary folder, removed afterwards
python examples/experiments/heater/demo.py --workdir some/empty/folder   # keep the project to inspect it
```

The example is synthetic: a flow-through water heater, `T_out = T_in + P / (m_dot cp)`. Version 1 writes cp in
kJ/(kg K) while the power is in W. The demo creates a throwaway git project and prints:

```
[ 3] run r1 on engine v1: outlet = 9575.7 C (rise 9555.7 K)
[ 4] record heater-outlet: H1 failed, record ..., engine issues at birth: none
[ 5] audit heater-energy-check: hand rise 9.556 K, engine/hand = 1000.0 -> engine defect found
[ 6] file EI-001 in issues.json with v1's content hashes (...)
[ 7] scan: experiment/heater-outlet ... -> suspect: computed with EI-001 (...; not fixed yet)
[ 9] scan: ... -> suspect: computed with EI-001 (...; fixed in ..., re-run on the fixed engine)
[10] re-run r1 on engine v2: outlet = 29.56 C (hand: 29.56 C), H1 held, record ... supersedes ...
[11] scan: heater-outlet latest result is clean
[12] gate, staged runs/r2.json (never recorded): REFUSED ['r2.json']
[13] gate, staged runs/r1.json (recorded): passed
```

Hand check of step 10: 20 C + 2000 W / (0.05 kg/s x 4186 J/(kg K)) = 29.556 C.

## Compared with MLflow-style experiment tracking

MLflow Tracking logs parameters, metrics, tags and artifacts per run and sets system tags such as the source git
commit when a run comes from a git repository ([tracking API docs](https://mlflow.org/docs/latest/ml/tracking/tracking-api/)).
It is mature, has a UI, a tracking server, a model registry and many integrations. This module has none of those.
It differs in what it refuses and what it propagates:

- **Plan before run.** The expectation is stored with its time, the recorder checks that the recorded hypothesis is
  the one first planned, and the report says whether the plan is older than the run files. A tracker logs what
  happened; it does not know what was expected.
- **Refusal rules.** `record()` raises instead of logging: no plan, a changed hypothesis without a reason, a number
  without a unit or without its run, uncommitted code. The commit gate refuses run data that was never recorded.
- **Engine-defect propagation.** A defect is registered against file content hashes, and every past result computed
  on those exact versions is labelled suspect until it is re-run. A git commit tag alone cannot do this when the
  same file content appears in many commits, or when a result was produced on a dirty tree.
- **Every imported file is fingerprinted**, not only the commit: the sha256 of each engine module in `sys.modules`.
- **Storage is append-only and git-mergeable.** Triggers forbid updates and deletes; each record is a JSON file that
  two people can add in parallel without conflicts.

The two can coexist: log rich run data to a tracker, and record the experiment card and its headline numbers here.

## Limitations

- Single-process, local store. No server, no UI, no access control. SQLite triggers stop accidental rewrites, not a
  determined user who edits the file.
- Tamper-evident, not tamper-proof. `check()` finds a record file whose content was edited, because the fingerprint
  and id no longer follow from it. Someone who edits a file and also recomputes its fingerprint, its id and the ids
  of every later record in its chain is not detected; git history (who changed which record file) is the defence.
  `imported_at` is not covered by the fingerprint. A record file edited by hand makes `rebuild()` and every later
  `add()` (which first imports pulled files) fail until it is restored from git.
- `loaded_files()` sees Python modules only. Compiled extensions, data files read at run time and external programs
  are covered only if the card lists them (`using`, `tools`, artifacts).
- "Plan before run" is judged from file modification times, which anyone can set and which some copy tools keep.
  It catches a plan written after the results by habit or mistake, not a forger. A run file written up to 1 s before
  the plan counts as after it. A plan made after the run is labelled, not refused.
- The commit gate is a pre-commit hook: `git commit --no-verify` skips it. With Git LFS the staged blob is a pointer
  file, so LFS-tracked run data fails the gate unless the pointer itself is recorded.
- Git is required for `record()`. Tests and the demo create throwaway repositories and need a working `git` that can
  commit without interactive signing.
- The engine-issue register is edited by hand or with `issues.save()`; there is no command to file an issue.
- Simplified from the system it was extracted from: people and agent-staffing fields were reduced to an optional
  `team` list; a shared synced object store was replaced by a local `objects/` folder; a legacy path for records made
  before the planning rule existed was removed; the trial-table analysis and page rendering were not included.

## Next

- Automatic analysis of trial tables (parameter sensitivity, failure reasons grouped) attached to each record.
- A pluggable object store (shared folder or bucket) behind the same content-addressed interface.
- Backfill: build cards for old runs found on disk, writing "not recorded at the time" where facts are missing.
- Link to `atoms_os.claims` so a claim's value can point at the experiment record that produced it.

This module will evolve. The catalogue has a `schema_version` row and the fingerprint starts with the tag
`atoms-record-v1`, so stores can be migrated; record files written by an earlier fingerprint scheme fail `check()`.
