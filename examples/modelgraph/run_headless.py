"""Run the demo model without a browser and print every computed value with its unit.

    python examples/modelgraph/run_headless.py [--method shadow_method=with_beta] [--set altitude_km=700]

The headline outputs (FINAL: battery_mass_kg and array_area_m2) are marked. A misspelled --set name is an
error that names the close matches, never silently ignored.

Tool runs are cached under $ATOMS_HOME/cache/modelgraph (default ./.atoms).
"""
import argparse
from pathlib import Path

from atoms_os.modelgraph import Model, describe, run

HERE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--method", action="append", default=[], metavar="KEY=METHOD")
    ap.add_argument("--set", action="append", default=[], metavar="NAME=VALUE")
    a = ap.parse_args()
    model = Model(HERE / "demo_satellite")
    cfg = model.config(dict(m.split("=", 1) for m in a.method))
    graph = describe(model, cfg)
    result = run(model, cfg, {k: float(v) for k, v in (s.split("=", 1) for s in a.set)})
    if "error" in result:
        raise SystemExit(result["error"])
    values = result["values"]
    print(f"{graph['title']}  methods: {cfg}")
    for n in graph["nodes"]:
        tag = "input " if n["input"] else "output"
        mark = "  <- FINAL" if n["name"] in graph["finals"] else ""
        print(f"  {tag} {n['name']:32s} {values[n['name']]:>16.6g} {n['unit']}{mark}")
    for r in result["runs"]:
        for x in r.get("runs", []):
            print(f"  receipt {r['node']}: {x['tool']} {x['version']}, cache {x['cache']}, "
                  f"result sha256 {x['result_sha256'][:12]}...")


if __name__ == "__main__":
    main()
