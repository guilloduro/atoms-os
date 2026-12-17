"""Pre-register an experiment before it runs, and show later, from file times and hashes, that the plan came first.

A hypothesis typed into a card after the results exist cannot be shown to have come first. A pre-registration
writes the question, the hypothesis, every factor with its levels and where each level comes from, the outputs and
the acceptance check, then appends a stamp (slug, UTC time, sha256 of PLAN.json, the hypothesis) to an append-only
log. Registering the same slug again overwrites PLAN.json but not the log, so the first hypothesis stays readable. ``check()``
later answers two questions: was the plan registered before the first run file was written, and is PLAN.json still
the file that was logged?

Each factor level also carries an evidence status, so a trial table's parameter values can be traced to how they
were obtained (opened a primary source, read only a search summary, assumed, measured, ...).

    from atoms_os.experiments import preregister as pr
    pr.plan("pipe-sweep", question=..., hypothesis=..., factors=[
        {"factor": "wall_mm", "levels": [0.5, 1.0], "unit": "mm", "status": "OPENED", "source": "supplier sheet p.2"}],
        outputs=["o.flow_kg_s"], acceptance="...", out_dir=folder, log=log_file)     # before the first run
    ... run ...
    pr.check(folder, run_files=[trials_csv], log=log_file)

Files: <out_dir>/PLAN.json, <out_dir>/factors.csv (one row per factor level with status and source), and the log.
"""
from __future__ import annotations

import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

STATUS = ("OPENED", "SEARCH-SUMMARY", "SNIPPET", "DERIVED", "ASSUMED", "INHERITED", "MEASURED", "RUN")


def _sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _log(log):
    if log is None:
        from .project import project
        return project().prereg_log
    return Path(log)


def plan(slug, question, hypothesis, factors, outputs, acceptance, out_dir, asked_by="", log=None) -> dict:
    """Write PLAN.json and factors.csv in out_dir and append the stamp to the log. Refuses a factor without levels,
    unit, a known status or a source, and an empty hypothesis ('none: exploratory' is allowed, said explicitly)."""
    if not str(hypothesis).strip():
        raise ValueError("hypothesis is empty: write what you expect, or 'none: exploratory'")
    for f in factors:
        miss = [k for k in ("factor", "levels", "unit", "status", "source") if not f.get(k) and f.get(k) != 0]
        if miss:
            raise ValueError(f"factor {f.get('factor')!r} lacks {miss}: no level without a source")
        if str(f["status"]).split()[0].upper() not in STATUS:
            raise ValueError(f"factor {f['factor']!r}: status {f['status']!r} is not one of {STATUS}")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    body = {"slug": slug, "registered_utc": now, "asked_by": asked_by, "question": question, "hypothesis": hypothesis,
            "factors": factors, "outputs": list(outputs), "acceptance": acceptance}
    p = out / "PLAN.json"
    p.write_text(json.dumps(body, indent=1, default=float), encoding="utf-8", newline="\n")
    with open(out / "factors.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["factor", "level", "unit", "status", "source"])
        for f in factors:
            for lv in f["levels"]:
                w.writerow([f["factor"], lv, f["unit"], f["status"], f["source"]])
    stamp = {"slug": slug, "registered_utc": now, "plan": p.resolve().as_posix(), "sha256": _sha(p),
             "hypothesis": hypothesis}
    log = _log(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(stamp) + "\n")
    return stamp


def check(out_dir, run_files, log=None) -> dict:
    """Was the plan registered before the first run file was written, and is PLAN.json unchanged since it was
    logged? Returns a dict to store under the card's 'preregistration'."""
    p = Path(out_dir) / "PLAN.json"
    if not p.is_file():
        return {"registered": False, "note": "no PLAN.json: hypothesis not pre-registered"}
    body = json.loads(p.read_text(encoding="utf-8"))
    sha = _sha(p)
    log = _log(log)
    stamps = ([json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
              if log.is_file() else [])
    mine = [s for s in stamps if s["slug"] == body["slug"] and s["sha256"] == sha]
    reg = datetime.fromisoformat(body["registered_utc"])
    times = [datetime.fromtimestamp(Path(f).stat().st_mtime, timezone.utc) for f in run_files if Path(f).is_file()]
    first = min(times) if times else None
    return {"registered": True, "registered_utc": body["registered_utc"], "plan_sha256": sha,
            "plan_unchanged_since_logged": bool(mine),
            "first_run_file_utc": first.isoformat(timespec="seconds") if first else None,
            "registered_before_run": bool(first and reg <= first and mine)}
