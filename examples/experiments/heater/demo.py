"""Demo of atoms_os.experiments on a SYNTHETIC water-heater model whose version 1 has a deliberate unit bug.

The demo builds a throwaway git project in a temporary folder (or in --workdir), and walks the whole lifecycle:

    plan -> run on engine v1 -> record -> an audit experiment finds the bug -> file EI-001 with v1's content hash
    -> scan marks the v1 result SUSPECT -> fix the engine (v2) -> re-run and record -> scan is clean
    -> the commit gate refuses an unrecorded run file and accepts a recorded one

Nothing is written outside the temporary folder.

    python examples/experiments/heater/demo.py [--workdir PATH]
"""
from __future__ import annotations

import argparse
import importlib
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
try:
    import atoms_os  # noqa: F401
except ImportError:                                       # running from a source checkout without installing
    sys.path.insert(0, str(HERE.parents[2] / "src"))

from atoms_os.experiments import gate, issues, plan, project, record, scan  # noqa: E402

# Operating point of the synthetic case.
POWER_W, FLOW_KG_S, INLET_C = 2000.0, 0.05, 20.0


def say(step, text):
    print(f"[{step:>2}] {text}")


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=atoms-demo", "-c", "user.email=demo@example.invalid",
                           *args], capture_output=True, text=True, check=True).stdout.strip()


def install_engine(root, version):
    shutil.copyfile(HERE / f"heater_v{version}.py", root / "heater" / "model.py")


def run_case(root, model, name):
    """One run of the engine at the operating point; the run file is what the record attaches."""
    t_out = model.outlet_temperature(POWER_W, FLOW_KG_S, INLET_C)
    out = root / "runs" / f"{name}.json"
    out.write_text(json.dumps({"p.power_W": POWER_W, "p.flow_kg_s": FLOW_KG_S, "p.inlet_C": INLET_C,
                               "o.outlet_C": t_out, "o.rise_K": t_out - INLET_C}, indent=1) + "\n",
                   encoding="utf-8", newline="\n")
    return t_out, out


OUTLET = {
    "slug": "heater-outlet", "title": "Outlet temperature of the heater at 2 kW",
    "question": "What is the outlet temperature at 2 kW, 0.05 kg/s and 20 C inlet?",
    "why": "Sizing check for a synthetic example product.", "asked_by": "example: design lead",
    "hypothesis": "The outlet rise is below 15 K.",
    "hypotheses": [{"id": "H1", "text": "the outlet rise is below 15 K", "decided_by": "o.rise_K of run r1 < 15 K",
                    "verdict": "open"}],
    "kind": "simulation", "method": "steady energy balance in heater/model.py", "using": ["heater/model.py"],
}

AUDIT = {
    "slug": "heater-energy-check", "title": "Engine against a hand energy balance",
    "question": "Does the engine's temperature rise equal P / (m_dot cp) computed by hand?",
    "why": "The outlet result looked implausible; test the engine itself.", "asked_by": "example: reviewer",
    "hypothesis": "Engine and hand calculation agree within 0.1 %.",
    "hypotheses": [{"id": "H1", "text": "engine rise / hand rise is within 0.999..1.001",
                    "decided_by": "o.ratio of run audit", "verdict": "open"}],
    "kind": "desk-screen", "method": "hand calculation with cp = 4186 J/(kg K) against the engine",
    "using": ["heater/model.py"],
}


def finish(card, run_name, run_file, results, verdict, answer, conclusion):
    return {**card, "setup": {"power": "2000 W", "flow": "0.05 kg/s", "inlet": "20 C"},
            "runs": [{"name": run_name, "file": run_file, "trials": 1}], "results": results,
            "hypotheses": [{**card["hypotheses"][0], "verdict": verdict}], "answer": answer, "next": "see transcript",
            "conclusion": conclusion, "limitations": "synthetic example; steady state; constant cp",
            "checks": "hand energy balance", "status": "draft"}


def demo(work: Path):
    root = work / "heater-project"
    (root / "heater").mkdir(parents=True)
    (root / "runs").mkdir()
    (root / "heater" / "__init__.py").write_text('"""Synthetic example engine."""\n', encoding="utf-8", newline="\n")
    (root / ".gitignore").write_text(".atoms/evidence.sqlite*\n.atoms/objects/\n__pycache__/\n", encoding="utf-8",
                                     newline="\n")
    install_engine(root, 1)
    git(root, "init", "-q")
    git(root, "add", "heater", ".gitignore")
    git(root, "commit", "-q", "-m", "engine v1")
    v1 = git(root, "rev-parse", "--short", "HEAD")
    proj = project(root=root, engine=("heater",))
    say(1, f"project {root.name}: engine heater/model.py v1 committed ({v1}); evidence in .atoms/")

    sys.path.insert(0, str(root))
    sys.dont_write_bytecode = True
    try:
        model = importlib.import_module("heater.model")

        pid = plan(OUTLET, proj)
        say(2, f"plan heater-outlet before running: H1 '{OUTLET['hypotheses'][0]['text']}' (plan record {pid[:10]})")
        try:
            record(finish(OUTLET, "r1", "runs/r1.json", [], "held", "-", "-"), project=proj)
        except ValueError as e:
            say(" ", f"(a record without results is refused: {e})")

        t1, _ = run_case(root, model, "r1")
        say(3, f"run r1 on engine v1: outlet = {t1:.1f} C (rise {t1 - INLET_C:.1f} K)")
        rid1, _ = record(finish(OUTLET, "r1", "runs/r1.json",
                                [{"name": "outlet temperature", "value": t1, "unit": "C", "conditions": "2 kW, 0.05 kg/s",
                                  "run": "r1"},
                                 {"name": "rise", "value": t1 - INLET_C, "unit": "K", "conditions": "2 kW", "run": "r1"}],
                                "failed", f"outlet {t1:.0f} C", "H1 failed: the rise is far above 15 K."), project=proj)
        say(4, f"record heater-outlet: H1 failed, record {rid1[:10]}, engine issues at birth: none")

        plan(AUDIT, proj)
        hand = POWER_W / (FLOW_KG_S * 4186.0)
        ratio = (model.outlet_temperature(POWER_W, FLOW_KG_S, INLET_C) - INLET_C) / hand
        (root / "runs" / "audit.json").write_text(json.dumps({"o.hand_rise_K": hand, "o.ratio": ratio}) + "\n",
                                                  encoding="utf-8", newline="\n")
        record(finish(AUDIT, "audit", "runs/audit.json",
                      [{"name": "engine / hand rise", "value": ratio, "unit": "1", "conditions": "2 kW", "run": "audit"}],
                      "failed", f"engine is {ratio:.0f} x the hand value", "The engine is wrong by a factor 1000."),
               project=proj)
        say(5, f"audit heater-energy-check: hand rise {hand:.3f} K, engine/hand = {ratio:.1f} -> engine defect found")

        bad = issues.content_hashes(root / "heater" / "model.py")
        issues.save([{
            "id": "EI-001", "title": "cp in kJ/(kg K) used with power in W", "status": "open",
            "what": "CP_WATER = 4.186 is in kJ/(kg K) but the balance uses power in W",
            "physics": "P = m_dot cp dT needs consistent units; dT is overstated by a factor 1000",
            "effect": "every outlet temperature from this version is wrong by a factor 1000 in the rise",
            "files": ["heater/model.py"], "found_by": {"experiment": "heater-energy-check", "how": "hand balance"},
            "bad_sha256": {"heater/model.py": bad}}], proj.issues_file)
        say(6, f"file EI-001 in issues.json with v1's content hashes ({', '.join(h[:10] for h in bad)})")

        for r, origin, ids in scan(proj):
            say(7, f"scan: {origin} {r[:10]} -> {issues.label(ids, issues.load(proj.issues_file))}")
        say(" ", "(the audit that found the issue is not marked: it holds the bad version on purpose)")

        install_engine(root, 2)
        git(root, "commit", "-q", "-am", "engine v2: cp in J/(kg K)")
        v2 = git(root, "rev-parse", "HEAD")
        reg = issues.load(proj.issues_file)
        reg[0].update(status="fixed", fixed_in=v2, fixed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      fix="cp written in J/(kg K)")
        issues.save(reg, proj.issues_file)
        say(8, f"fix: engine v2 committed ({v2[:7]}); EI-001 marked fixed")
        for r, origin, ids in scan(proj):
            say(9, f"scan: {origin} {r[:10]} -> {issues.label(ids, issues.load(proj.issues_file))}")

        model = importlib.reload(model)
        t2, _ = run_case(root, model, "r1")
        rid2, _ = record(finish(OUTLET, "r1", "runs/r1.json",
                                [{"name": "outlet temperature", "value": t2, "unit": "C", "conditions": "2 kW, 0.05 kg/s",
                                  "run": "r1"},
                                 {"name": "rise", "value": t2 - INLET_C, "unit": "K", "conditions": "2 kW", "run": "r1"}],
                                "held", f"outlet {t2:.2f} C", "H1 held: the rise is below 15 K."), project=proj)
        say(10, f"re-run r1 on engine v2: outlet = {t2:.2f} C (hand: {INLET_C + hand:.2f} C), H1 held, "
                f"record {rid2[:10]} supersedes {rid1[:10]}")

        hits = [h for h in scan(proj) if h[1] == "experiment/heater-outlet"]
        say(11, "scan: heater-outlet latest result is " + ("SUSPECT" if hits else "clean"))
        from atoms_os.experiments import Archive
        with Archive(proj.db) as arc:
            rows = arc.db.execute("SELECT id, outcome, provenance FROM records WHERE origin='experiment/heater-outlet' "
                                  "AND outcome != 'planned' ORDER BY imported_at").fetchall()
            reg = issues.load(proj.issues_file)
            for r in rows:
                ids = issues.affected({"kind": "study", "origin": "experiment/heater-outlet",
                                       "provenance": r["provenance"]}, reg)
                say(" ", f"  history {r['id'][:10]} {r['outcome']:<8} {'SUSPECT (' + ids[0] + ')' if ids else 'clean'}")

        (root / "runs" / "r2.json").write_text('{"o.outlet_C": 31.0}\n', encoding="utf-8", newline="\n")
        git(root, "add", "runs/r2.json")
        bad_files = gate.check(root, proj.db, proj.home)
        say(12, "gate, staged runs/r2.json (never recorded): " + ("REFUSED " + str([Path(b).name for b in bad_files])
                                                                  if bad_files else "passed"))
        git(root, "reset", "-q", "runs/r2.json")
        git(root, "add", "runs/r1.json")
        say(13, "gate, staged runs/r1.json (recorded): " + ("REFUSED" if gate.check(root, proj.db, proj.home)
                                                             else "passed"))
    finally:
        sys.path.remove(str(root))
        for name in [m for m in sys.modules if m == "heater" or m.startswith("heater.")]:
            del sys.modules[name]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--workdir", type=Path, help="keep the demo project here (must be empty or absent)")
    a = ap.parse_args(argv)
    print("atoms_os.experiments demo: SYNTHETIC water heater, engine v1 has a unit bug\n")
    if a.workdir:
        a.workdir.mkdir(parents=True, exist_ok=True)
        demo(a.workdir)
    else:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            demo(Path(d))
    print("\ndone")


if __name__ == "__main__":
    main()
