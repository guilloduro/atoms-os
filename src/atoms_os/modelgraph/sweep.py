"""Parameter sweeps and Pareto fronts for any model the viewer can run.

A sweep is nested range loops: every swept input takes start, start+step, ... up to stop (stop included when
it falls on the grid); the other inputs stay fixed. Every combination is one design. Objectives are outputs to
maximise or minimise; the Pareto set is every design that no other design beats on all objectives at once
(non-dominated sorting from pymoo: Blank and Deb, IEEE Access 8, 2020, doi:10.1109/ACCESS.2020.2990567).

Used by the viewer (POST /api/sweep) and from the command line:
    python -m atoms_os.modelgraph.sweep examples/modelgraph/demo_satellite \\
        --sweep altitude_km=400:1200:50 --sweep beta_deg=0:60:15 --method shadow_method=with_beta \\
        --min battery_mass_kg --min array_area_m2

The CSV goes to ``--out`` if given, otherwise to ``$ATOMS_HOME/sweeps/sweep-<UTC time>.csv`` (``ATOMS_HOME``
defaults to ``./.atoms``), never loose in the working folder.
"""
from __future__ import annotations

import argparse
import csv
import itertools
import math
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from .model import Model, run, unknown_inputs_message

MAX_POINTS = 100_000


def grid_values(start, stop, step):
    """Like range(start, stop + step, step) for floats, without rounding drift."""
    if step <= 0 or stop < start:
        raise ValueError(f"need step > 0 and stop >= start (got {start}:{stop}:{step})")
    n = int(math.floor((stop - start) / step + 1e-9)) + 1
    return [round(start + i * step, 12) for i in range(n)]


def pareto(F):
    """Indices of the non-dominated rows of F (every column minimised) and each row's front rank."""
    if len(F) == 0:
        return [], []
    import numpy as np
    from pymoo.util.nds.non_dominated_sorting import NonDominatedSorting

    fronts, rank = NonDominatedSorting().do(np.asarray(F, dtype=float), return_rank=True)
    return sorted(int(i) for i in fronts[0]), [int(r) for r in rank]


def run_sweep(model, cfg, fixed, ranges, objectives):
    """ranges: {input: (start, stop, step)}; objectives: {output: "max" | "min"}.

    Designs that raise (e.g. no sun-synchronous orbit exists) are listed in ``failed``, not dropped silently."""
    unknown = model.unknown_inputs(list(fixed) + list(ranges), cfg)
    if unknown:
        raise ValueError(unknown_inputs_message(unknown))
    needed = set(model.input_names(cfg))
    unused = [k for k in ranges if k not in needed]
    if unused:
        raise ValueError(f"not an input of the model with these methods (sweeping it changes nothing): "
                         f"{', '.join(unused)}")
    bad = [o for o, sense in objectives.items() if sense not in ("max", "min")]
    if bad:
        raise ValueError(f"objective sense must be 'max' or 'min': {', '.join(bad)}")
    axes = {k: grid_values(*v) for k, v in ranges.items()}
    total = math.prod(len(v) for v in axes.values()) if axes else 1
    if total > MAX_POINTS:
        raise ValueError(f"{total:,} designs is more than the {MAX_POINTS:,} limit; use a larger step")
    t0 = time.time()
    rows, failed = [], []
    names = list(axes)
    for combo in itertools.product(*axes.values()):
        point = {**fixed, **dict(zip(names, combo))}
        r = run(model, cfg, point)
        if "values" in r:
            rows.append(r["values"])
        else:
            failed.append({**dict(zip(names, combo)), "error": r["error"]})
    front, rank = [], []
    if objectives and rows:
        missing = [o for o in objectives if o not in rows[0] or rows[0][o] is None]
        if missing:
            raise ValueError(f"not a numeric output of the model: {', '.join(missing)}")
        F = [[(-row[o] if sense == "max" else row[o]) for o, sense in objectives.items()] for row in rows]
        front, rank = pareto(F)
    return {
        "swept": names, "objectives": objectives, "config": cfg,
        "columns": list(rows[0]) if rows else [], "rows": rows,
        "pareto": front, "rank": rank, "failed": failed,
        "seconds": round(time.time() - t0, 3), "designs": total,
    }


def _range_arg(text):
    name, spec = text.split("=", 1)
    start, stop, step = (float(x) for x in spec.split(":"))
    return name, (start, stop, step)


def default_out() -> Path:
    """``$ATOMS_HOME/sweeps/sweep-<UTC time>.csv``; ``ATOMS_HOME`` defaults to ``./.atoms``."""
    home = Path(os.environ.get("ATOMS_HOME") or Path.cwd() / ".atoms")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return home / "sweeps" / f"sweep-{stamp}.csv"


def main(argv=None):
    """Run a sweep from the command line, write the CSV and return its path."""
    ap = argparse.ArgumentParser(prog="python -m atoms_os.modelgraph.sweep", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model", help="model package folder, .py file or importable module name")
    ap.add_argument("--sweep", action="append", default=[], type=_range_arg, metavar="NAME=START:STOP:STEP")
    ap.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", help="fix an input")
    ap.add_argument("--method", action="append", default=[], metavar="KEY=METHOD")
    ap.add_argument("--max", action="append", default=[], metavar="OUTPUT")
    ap.add_argument("--min", action="append", default=[], metavar="OUTPUT")
    ap.add_argument("--out", help="CSV file to write (default: $ATOMS_HOME/sweeps/sweep-<UTC time>.csv)")
    a = ap.parse_args(argv)
    model = Model(a.model)
    cfg = model.config(dict(m.split("=", 1) for m in a.method))
    fixed = {k: float(v) for k, v in (s.split("=", 1) for s in a.set)}
    objectives = {**{o: "max" for o in a.max}, **{o: "min" for o in a.min}}
    res = run_sweep(model, cfg, fixed, dict(a.sweep), objectives)
    on_front = set(res["pareto"])
    out = Path(a.out) if a.out else default_out()
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(res["columns"] + ["pareto_rank", "on_pareto_front"])
        for i, row in enumerate(res["rows"]):
            w.writerow([row[c] for c in res["columns"]] + [res["rank"][i] if res["rank"] else "", i in on_front])
    print(f"{len(res['rows'])} designs in {res['seconds']} s, {len(res['failed'])} failed, "
          f"{len(on_front)} on the Pareto front -> {out}")
    return out


if __name__ == "__main__":
    main()
