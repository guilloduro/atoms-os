# Example: bracket project (synthetic)

A small-satellite equipment bracket, made up to show what the claims checker finds. Every number, document
and decision here is an example value. "Launcher A" and "Launcher B" are fictional. Owners are roles.

```
needs/bracket.toml   needs written by people (the baseline)
claims.toml          tool files the checker should also read
tools/design.json    the limits a sizing tool gates on (read by the example_sizer_json adapter)
```

Run from the repository root:

```
python -m atoms_os.claims.conflicts examples/claims/bracket-project
```

Expected findings (3, in the order printed), and why:

| rule | claims | why |
|---|---|---|
| no_owner | N-004 | the wall-thickness limit has nobody who can be asked why |
| soft_used_as_hard | design.json:f1_min_Hz | Launcher A only recommends 35 Hz; the sizer treats it as a hard limit |
| overruled_but_used | N-003, design.json:mass_max_kg | the lead engineer ruled the mass allocation non-binding (D-007), but the sizer still rejects designs above 0.30 kg |

Not a finding: N-001 (35 Hz) and N-002 (20 Hz) are both first natural frequencies, but under different
conditions (secondary structure on Launcher A, primary longitudinal mode on Launcher B), so they are different
claims. N-001 and the sizer's 35 Hz agree in value, so there is no value conflict either.

The command exits 1 because there are findings (it exits 0 on a clean project), so it can fail a CI step.
Add `--no-fail` to print and record the findings but exit 0.

Each run appends one `check_run` event to `events.jsonl` in this folder (ignored by git).
