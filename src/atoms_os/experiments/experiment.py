"""Experiments: every computation is recorded as one card with a lifecycle that code enforces.

Lifecycle:

1. ``plan(card)`` runs before anything else. It records the question, why it was asked, who asked, what is expected
   (a hypothesis text plus hypotheses H1..Hn, each with the number that will decide it), the method and the engine
   files it will use. The plan is stored as a 'study' record with outcome 'planned' and the time it was stored.
2. ``record(card)`` closes it. It refuses:
   - an experiment that was never planned, unless the card says ``exploratory`` and gives the reason;
   - a hypothesis that differs from the one in ANY plan stored for the slug (the first one included, so planning
     again after seeing a result does not hide the change), unless ``hypothesis_changed`` says why;
   - results that are not numbers with a unit, or that do not name the run they came from;
   - run files or 'using' files that do not exist;
   - code named in 'using' that is modified or untracked (the number must come from committed code);
   - a project that is not a git checkout (no commit to point at).
   It also checks that the first plan came before the run: it compares the plan's time with the modification time
   of the earliest run file. The report says "Written before the run" only when that holds; otherwise it says the
   plan came after the run file and when each was written. This is a check of file times, which anyone can set; it
   catches a plan written after the results by mistake or habit, not a forger.
3. Provenance is stamped by the recorder, never typed: git commit, branch and dirty files; the sha256 of every file
   named in 'using' and of every engine source file the process actually imported (read from ``sys.modules``), with
   each file's git blob and state; Python and library versions; the external tools a run used.
4. The finished record supersedes its plan in the append-only evidence store; the plan stays. A re-run of the same
   slug supersedes the previous result; the old one stays too.
5. If the engine-issue register lists any stamped file version as bad, the record is marked suspect at birth.

A card is a plain dict. ``CARD_FIELDS`` documents each field.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import issues as engine_issues
from .archive import Archive
from .project import Project, project as _project

CARD_FIELDS = {
    "slug": "short id, stable across versions of the same experiment (e.g. 'beam-deflection-v1')",
    "title": "one line",
    "question": "the question the experiment answers",
    "why": "why it was asked, in a sentence",
    "asked_by": "who asked (a role or a reference to the request)",
    "hypothesis": "what is expected before running, in words (or 'none: exploratory')",
    "method": "how: the model, the solver, the search, and what is assumed",
    "using": "engine modules and scripts used (paths relative to the project root); their sha256 are stamped",
    "setup": "fixed scenario and the parameters varied with their ranges",
    "runs": "list of runs: {name, file, trials, seed, notes}",
    "results": "headline numbers: list of {name, value, unit, conditions, run}",
    "conclusion": "what the results say, inside their conditions",
    "limitations": "what is not modelled or not checked and could change the answer",
    "checks": "independent checks done (hand calculation, other solver, review) and their outcome",
    "status": "draft | reviewed | superseded",
    "variant": "optional: the design variant(s) this covers, comma separated",
}

# Typed attributes, so experiments can be filtered. name -> (type, allowed values, when it is filled).
OUTCOMES = ("held", "failed", "partly", "open", "exploratory")
VERDICTS = ("held", "failed", "partly")          # a hypothesis is 'open' only in the plan
ATTRIBUTES = {
    "kind": ("one of", "project.experiment_kinds", "plan"),
    "hypotheses": ("list of {id, text, decided_by, verdict}", "ids H1..; verdict 'open' at plan", "plan + record"),
    "requirements": ("list of ids", "project.id_patterns['requirements']", "plan, optional"),
    "systems": ("list of ids", "project.id_patterns['systems']", "plan, optional"),
    "topic": ("list of tags", "project.id_patterns['topic']", "plan, optional"),
    "team": ("list of {role, part}", "who did which part (a person or an agent)", "plan, optional"),
    "builds_on": ("list of {slug, why}", "earlier experiments", "optional"),
    "outcome": ("one of", OUTCOMES, "derived from the verdicts at record"),
    "answer": ("one line", "the answer to the question, with its number", "record"),
    "next": ("one line", "what this decides and the next experiment", "record"),
}
TOOL_KEYS = ("name", "version", "files")
NOT_RECORDED = "not recorded"
# A run file written up to this long before the plan still counts as after it (file-system timestamp resolution).
MTIME_TOLERANCE_S = 1.0
_H = re.compile(r"^H\d+$")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")


# --------------------------------------------------------------------------------------------------- git and files
def _git(root, *args) -> str:
    """git output (not stripped: porcelain lines start with a space); '' when git fails."""
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=60,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _porcelain(root, *paths) -> dict[str, str]:
    """{path relative to root: 'modified' | 'untracked'} for the given paths (all tracked changes when none)."""
    prefix = _git(root, "rev-parse", "--show-prefix").strip()
    out = {}
    for line in _git(root, "status", "--porcelain=v1", "--untracked-files=all", "--", *paths).splitlines():
        if len(line) < 4:
            continue
        code, path = line[:2], line[3:].strip().strip('"')
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        if prefix and path.startswith(prefix):
            path = path[len(prefix):]
        out[path] = "untracked" if code == "??" else "modified"
    return out


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def loaded_files(root, packages=()) -> list[str]:
    """Every engine source file this process has imported, as paths relative to root. A module counts when its file
    lies under root and, if ``packages`` is given, its top-level name is one of them. The calling script
    (``__main__``) counts whenever it lies under root. Read from ``sys.modules``: it holds what the run really used,
    not a list someone typed."""
    root = Path(root).resolve()
    out = set()
    for name, mod in list(sys.modules.items()):
        f = getattr(mod, "__file__", None)
        if not f:
            continue
        if packages and name != "__main__" and name.split(".")[0] not in packages:
            continue
        try:
            rel = Path(f).resolve().relative_to(root)
        except (ValueError, OSError):
            continue
        if rel.suffix == ".py" and not any(p.startswith(".") or p in ("site-packages", "__pycache__") for p in rel.parts):
            out.add(rel.as_posix())
    return sorted(out)


def file_states(root, paths) -> dict:
    """git's blob id of each file (line endings normalised, so the same on every OS) and its state when the run was
    recorded: committed, modified or untracked."""
    root = Path(root)
    paths = [p for p in paths if (root / p).is_file()]
    if not paths:
        return {}
    status = _porcelain(root, *paths)
    blobs = _git(root, "hash-object", "--", *paths).split()
    return {p: {"git_blob": blobs[i] if i < len(blobs) else "", "state": status.get(p, "committed")}
            for i, p in enumerate(paths)}


def _has(dist) -> bool:
    try:
        from importlib.metadata import version
        version(dist)
        return True
    except Exception:
        return False


def engine_provenance(proj: Project, using=()) -> dict:
    """Commit, branch, dirty files, sha256 of each file used ('missing' when it does not exist yet), Python and
    library versions, and the time. Nobody types these."""
    root = proj.root
    dirty = [line[3:] for line in _git(root, "status", "--porcelain=v1", "--untracked-files=no").splitlines() if line]
    files = {}
    for rel in using:
        p = root / rel
        files[rel] = _sha256(p) if p.is_file() else "missing"
    try:
        from importlib.metadata import version
        libs = {k: version(k) for k in proj.libraries if _has(k)}
    except Exception:
        libs = {}
    return {"engine_commit": _git(root, "rev-parse", "HEAD").strip(),
            "engine_branch": _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip(),
            "engine_dirty_files": dirty, "file_sha256": files, "python": platform.python_version(),
            "libraries": libs, "recorded_at": datetime.now(timezone.utc).isoformat(),
            "evidence_type": "computed, not measured"}


def tool_inputs(card, root) -> list[Path]:
    """Files of programs outside Python that the card declares (e.g. a CAD model or a solver input deck). Each tool
    needs a name, a version and at least one existing file. Returns the files to store with the record."""
    out = []
    for t in card.get("tools") or []:
        if not isinstance(t, dict) or not all(t.get(k) for k in TOOL_KEYS) or not isinstance(t["files"], list):
            raise ValueError(f"each tool needs {', '.join(TOOL_KEYS)} (a list of files): {t}")
        for f in t["files"]:
            p = Path(f) if Path(f).is_absolute() else Path(root) / f
            if not p.is_file():
                raise ValueError(f"{t['name']}: file not found: {f}")
            out.append(p)
    return out


# --------------------------------------------------------------------------------------------------- validation
def derive_outcome(hypotheses) -> str:
    """all held -> held; all failed -> failed; any open -> open; otherwise partly."""
    v = [h.get("verdict") for h in hypotheses]
    if not v or "open" in v:
        return "open"
    if all(x == "held" for x in v):
        return "held"
    if all(x == "failed" for x in v):
        return "failed"
    return "partly"


def validate_attributes(card, proj: Project, stage="record") -> bool:
    """Check the typed attributes. stage 'plan': kind, hypotheses all 'open'. stage 'record': verdicts set, outcome
    equal to the one the verdicts give, answer and next present."""
    bad = []

    def need(k):
        if card.get(k) in (None, "", [], {}):
            bad.append(f"{k} missing")
            return False
        return True

    if need("kind") and card["kind"] not in proj.experiment_kinds:
        bad.append(f"kind must be one of {proj.experiment_kinds}")
    for k, pat in proj.id_patterns.items():
        if card.get(k) not in (None, [], ()):
            if not isinstance(card[k], list) or any(not re.match(pat, str(x)) for x in card[k]):
                bad.append(f"{k} must be a list of ids matching {pat}")
    for m in card.get("team") or []:
        if not (isinstance(m, dict) and m.get("role") and m.get("part")):
            bad.append(f"team member needs role and part: {m}")
    hyps = card.get("hypotheses")
    if need("hypotheses"):
        ids = [h.get("id") for h in hyps]
        if len(set(ids)) != len(ids) or any(not _H.match(str(i)) for i in ids):
            bad.append("hypotheses need unique ids H1, H2, ...")
        for h in hyps:
            if not (h.get("text") and h.get("decided_by")):
                bad.append(f"hypothesis {h.get('id')} needs text and decided_by (the number that decides it)")
            allowed = ("open",) if stage == "plan" else VERDICTS + (("open",) if card.get("exploratory") else ())
            if h.get("verdict") not in allowed:
                bad.append(f"hypothesis {h.get('id')} verdict must be one of {allowed} at stage {stage}")
    if need("outcome"):
        if card["outcome"] not in OUTCOMES:
            bad.append(f"outcome must be one of {OUTCOMES}")
        elif hyps and not bad:
            want = "open" if stage == "plan" else ("exploratory" if card.get("exploratory") else derive_outcome(hyps))
            if card["outcome"] != want:
                bad.append(f"outcome is {card['outcome']!r} but the hypothesis verdicts give {want!r}")
    if stage == "record":
        for k in ("answer", "next"):
            need(k)
    for b in card.get("builds_on") or []:
        if not (isinstance(b, dict) and b.get("slug") and b.get("why")):
            bad.append("builds_on entries need slug and why")
    if bad:
        raise ValueError("experiment attributes incomplete or wrong: " + "; ".join(bad))
    return True


def filter_labels(card) -> list[str]:
    """Flat labels for filtering: kind, outcome, status, req, sys, topic."""
    out = [f"{k}:{card[k]}" for k in ("kind", "outcome", "status") if card.get(k)]
    for k, pre in (("requirements", "req"), ("systems", "sys"), ("topic", "topic")):
        out += [f"{pre}:{x}" for x in card.get(k) or []]
    return out


def validate(card, proj: Project) -> bool:
    """Required fields present and non-empty; results are numbers with a unit and name their run; run files and
    'using' files exist; a 'reviewed' card names its review file and verdict."""
    missing = [k for k in proj.required if card.get(k) in (None, "", [], {})]
    if missing:
        raise ValueError("experiment card incomplete: " + ", ".join(missing))
    if not _SLUG.match(str(card["slug"])):
        raise ValueError("slug must be lowercase letters, digits and dashes: " + str(card["slug"]))
    if card["status"] not in ("draft", "reviewed", "superseded"):
        raise ValueError("status must be draft, reviewed or superseded")
    run_names = set()
    for run in card["runs"]:
        if "name" not in run or "file" not in run:
            raise ValueError("each run needs a name and its file: " + str(run))
        if not (proj.root / run["file"]).is_file():
            raise ValueError("run file does not exist: " + run["file"])
        run_names.add(run["name"])
    for r in card["results"]:
        if not {"name", "value", "unit", "conditions", "run"} <= set(r):
            raise ValueError("each result needs name, value, unit, conditions, run: " + str(r))
        if not isinstance(r["value"], (int, float)) or isinstance(r["value"], bool):
            raise ValueError("result value must be a number: " + r["name"])
        if not str(r["unit"]).strip():
            raise ValueError(f"result {r['name']!r} has no unit (write '1' for a dimensionless number)")
        if r["run"] != "all" and r["run"] not in run_names:
            raise ValueError(f"result {r['name']!r} names run {r['run']!r}, which is not in runs")
    for f in card["using"]:
        if not (proj.root / f).is_file():
            raise ValueError("file in 'using' does not exist: " + f)
    if card["status"] == "reviewed":
        rv = card.get("review") or {}
        if not rv.get("verdict") or not rv.get("path") or not (proj.root / rv["path"]).is_file():
            raise ValueError("a reviewed card needs review = {path (existing file), verdict}")
    return True


# --------------------------------------------------------------------------------------------------- reports
def _list(v):
    return ", ".join(str(x) for x in v) if v else NOT_RECORDED


def attribute_table(card) -> list[str]:
    rows = [("kind", card.get("kind") or NOT_RECORDED), ("outcome", card.get("outcome") or NOT_RECORDED),
            ("status", card.get("status") or NOT_RECORDED), ("variant", card.get("variant") or "-"),
            ("requirements", _list(card.get("requirements"))), ("systems", _list(card.get("systems"))),
            ("topic", _list(card.get("topic")))]
    return ["| attribute | value |", "|---|---|"] + [f"| {k} | {v} |" for k, v in rows]


def _run_clause(planning) -> str:
    return f"run file {planning['first_run_file']} was written {planning['first_run_file_utc'][:19]} UTC"


def _planning_line(planning) -> str:
    """One sentence on how the experiment was planned. "Written before the run" only when record() checked that the
    plan is older than every run file."""
    if planning.get("plan_id"):
        where = f"plan record `{planning['plan_id'][:10]}`, {planning['planned_at'][:19]} UTC"
        if planning.get("before_run"):
            s = f"Written before the run: {where}; the earliest {_run_clause(planning)}."
        elif planning.get("before_run") is False:
            s = (f"Planned AFTER the run: {where}, but {_run_clause(planning)}, before the plan. This record does not "
                 "show that the expectation came first.")
        else:
            s = f"Planned: {where}. When the run happened is not known."
        if planning.get("hypothesis_changed"):
            s += (f" The first plan expected: \"{planning['planned_hypothesis']}\". Changed because: "
                  f"{planning['hypothesis_changed']}")
        return s
    if planning.get("preregistered_at"):
        where = (f"pre-registered {planning['preregistered_at'][:19]} UTC, {planning['plan_file']} sha256 "
                 f"`{planning['plan_sha256'][:12]}` unchanged since it was logged")
        if planning.get("before_run"):
            s = f"Written before the run: {where}; the earliest {_run_clause(planning)}."
        elif planning.get("before_run") is False:
            s = (f"Pre-registered AFTER the run: {where}, but {_run_clause(planning)}, before the registration. This "
                 "record does not show that the expectation came first.")
        else:
            s = f"Pre-registered: {where}. When the run happened is not known."
        if planning.get("hypothesis_changed"):
            s += (f" Hypothesis first registered: \"{planning['first_hypothesis']}\". Changed because: "
                  f"{planning['hypothesis_changed']}")
        return s
    if planning.get("exploratory"):
        return "Not planned: exploratory run. Reason: " + planning["exploratory"]
    return ""


def report_md(card, prov, figures=(), issues=()) -> str:
    """The readable report, in a fixed order: title, suspect banner, attributes, answer, question, why, expected,
    method, using, setup, runs, results, verdicts, conclusion, figures, limitations, checks, next, team, provenance."""
    L = [f"# {card['title']}", "",
         f"Experiment `{card['slug']}` | recorded {prov['recorded_at'][:16]} UTC | engine {prov['engine_commit'][:10]} "
         f"on {prov['engine_branch']}" + (" (UNCOMMITTED CHANGES)" if prov["engine_dirty_files"] else ""), ""]
    if prov.get("engine_issues"):
        L += ["> **" + engine_issues.label(prov["engine_issues"], issues) + "**", ""]
    L += attribute_table(card) + [""]
    L += ["## Answer", "", card.get("answer") or NOT_RECORDED, "",
          "## Question", "", card["question"], "",
          "## Why, and who asked", "", card["why"], "", f"Asked by: {card['asked_by']}", "",
          "## Expected", "", card["hypothesis"], ""]
    hyps = card.get("hypotheses") or []
    if hyps:
        L += ["| id | hypothesis | decided by |", "|---|---|---|"]
        L += [f"| {h['id']} | {h['text']} | {h['decided_by']} |" for h in hyps] + [""]
    L += [_planning_line(card.get("planning") or {}), "", "## Method (how)", "", card["method"], "",
          "## Using", "", "| file | sha256 |", "|---|---|"]
    L += [f"| `{f}` | `{h[:16]}` |" for f, h in prov["file_sha256"].items()]
    L += ["", "## Setup", ""]
    setup = card["setup"]
    L += [f"- **{k}**: {v}" for k, v in setup.items()] if isinstance(setup, dict) else [str(setup)]
    L += ["", "## Runs", "", "| run | file | trials | seed | notes |", "|---|---|---|---|---|"]
    L += [f"| {r['name']} | `{r['file']}` | {r.get('trials', '-')} | {r.get('seed', '-')} | {r.get('notes', '')} |"
          for r in card["runs"]]
    L += ["", "## Results", "", "| result | value | unit | conditions |", "|---|---|---|---|"]
    L += [f"| {r['name']} | {r['value']:.4g} | {r['unit']} | {r['conditions']} |" for r in card["results"]]
    if hyps:
        L += ["", "## Hypotheses: held or failed", "", "| id | verdict | decided by |", "|---|---|---|"]
        L += [f"| {h['id']} | **{h.get('verdict', 'open')}** | {h['decided_by']} |" for h in hyps]
    L += ["", "## Conclusion", "", card["conclusion"], ""]
    if figures:
        L += ["## Figures", ""]
        for role, name in figures:
            L += [f"![{name}]({name})", ""] if role == "figure" else [f"- {role}: [{name}]({name})", ""]
    L += ["## Limitations", "", card["limitations"], "", "## Checks", "", card["checks"], "", "## Next", "",
          card.get("next") or NOT_RECORDED, ""]
    if card.get("builds_on"):
        L += ["Builds on: " + "; ".join(f"`{b['slug']}` ({b['why']})" for b in card["builds_on"]), ""]
    if card.get("team"):
        L += ["## Team", "", "| role | part |", "|---|---|"] + [f"| {m['role']} | {m['part']} |" for m in card["team"]]
        L += [""]
    if card.get("preregistration"):
        L += ["## Pre-registration", "", "```json", json.dumps(card["preregistration"], indent=1), "```", ""]
    L += ["## Provenance", "", "```json", json.dumps(prov, indent=1), "```", ""]
    return "\n".join(L)


# --------------------------------------------------------------------------------------------------- plan / record
def _origin(card) -> str:
    return f"experiment/{card['slug']}"


def plan(card, project: Project | None = None) -> str:
    """Record an experiment at the idea, before anything runs. Writes ``<slug>/PLAN.md`` and ``plan.json`` and adds a
    'study' record with outcome 'planned'. Returns the plan's record id. Files in 'using' may not exist yet (the
    study script is often written after the plan); they are listed as 'to be written' and record() requires them."""
    proj = project or _project()
    missing = [k for k in proj.plan_fields if not card.get(k)]
    if missing:
        raise ValueError("a plan needs, before anything runs: " + ", ".join(missing))
    if not _SLUG.match(str(card["slug"])):
        raise ValueError("slug must be lowercase letters, digits and dashes: " + str(card["slug"]))
    if proj.require_attributes or card.get("kind") or card.get("hypotheses"):
        validate_attributes({**card, "outcome": card.get("outcome") or "open"}, proj, stage="plan")
        card = {**card, "outcome": "open", "status": card.get("status") or "draft"}
        card["labels"] = filter_labels(card)
    prov = engine_provenance(proj, card["using"])
    folder = proj.experiments / card["slug"]
    folder.mkdir(parents=True, exist_ok=True)
    md, js = folder / "PLAN.md", folder / "plan.json"
    L = [f"# Plan: {card['title']}", "",
         f"Experiment `{card['slug']}` | planned {prov['recorded_at'][:16]} UTC | engine {prov['engine_commit'][:10]} "
         f"on {prov['engine_branch']}", ""]
    if card.get("kind"):
        L += attribute_table(card) + [""]
    L += ["## Question", "", card["question"], "", "## Why, and who asked", "", card["why"], "",
          f"Asked by: {card['asked_by']}", "", "## What we expect", "", card["hypothesis"], ""]
    if card.get("hypotheses"):
        L += ["| id | hypothesis | decided by |", "|---|---|---|"]
        L += [f"| {h['id']} | {h['text']} | {h['decided_by']} |" for h in card["hypotheses"]] + [""]
    L += ["## How", "", card["method"], "", "## Will use", ""]
    L += [f"- `{f}` " + ("(to be written)" if h == "missing" else f"`{h[:16]}`") for f, h in prov["file_sha256"].items()]
    L += [""]
    if card.get("setup"):
        s = card["setup"]
        L += ["## Setup", "", s if isinstance(s, str) else json.dumps(s, indent=1), ""]
    md.write_text("\n".join(L), encoding="utf-8", newline="\n")
    js.write_text(json.dumps({"card": card, "provenance": prov}, indent=1, default=float), encoding="utf-8",
                  newline="\n")
    with Archive(proj.db, kinds=proj.kinds) as arc:
        return arc.add("study", card["title"], {**card, "stage": "planned"}, origin=_origin(card),
                       variant=card.get("variant", ""), outcome="planned", provenance=prov,
                       artifacts=[("plan", md), ("plan card", js)])


def _norm(text) -> str:
    return " ".join(str(text).split())


def _first_run_file(card, proj: Project):
    """(path, UTC modification time) of the earliest-written run file of the card, or (None, None)."""
    times = [(datetime.fromtimestamp((proj.root / r["file"]).stat().st_mtime, timezone.utc), r["file"])
             for r in card.get("runs") or [] if (proj.root / r["file"]).is_file()]
    if not times:
        return None, None
    t, f = min(times)
    return f, t


def _when(card, proj: Project, planned_utc: str) -> dict:
    """Whether the plan (time planned_utc) is older than every run file, within MTIME_TOLERANCE_S."""
    f, t = _first_run_file(card, proj)
    if f is None:
        return {"before_run": None}
    planned = datetime.fromisoformat(planned_utc.replace("Z", "+00:00"))
    if planned.tzinfo is None:
        planned = planned.replace(tzinfo=timezone.utc)
    return {"first_run_file": f, "first_run_file_utc": t.isoformat(timespec="microseconds"),
            "before_run": (t - planned).total_seconds() >= -MTIME_TOLERANCE_S}


def _preregistered(card, proj: Project, log=None):
    """A plan written with ``preregister.plan()`` counts as the plan. PLAN.json must still have the sha256 of the
    latest log line for this slug. The card's hypothesis must equal (after whitespace normalisation) the hypothesis
    of every registration of the slug (the first one included: registering again does not hide a change), or say why it
    changed (hypothesis_changed). A log line written before the hypothesis was logged counts as unknown, so a slug
    registered more than once with such a line also needs the reason."""
    log = Path(log) if log else proj.prereg_log
    if not log.is_file():
        return None
    lines = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]
    mine = [x for x in lines if x.get("slug") == card["slug"]]
    if not mine:
        return None
    first, e = mine[0], mine[-1]
    p = Path(e["plan"])
    if not p.is_absolute():
        p = proj.root / p
    if not p.is_file() or _sha256(p) != e["sha256"]:
        raise ValueError(f"the pre-registered plan of {card['slug']!r} ({p}) is missing or changed after it was logged")
    planned = json.loads(p.read_text(encoding="utf-8")).get("hypothesis", "")
    out = {"preregistered_at": first["registered_utc"], "plan_file": p.name, "plan_sha256": e["sha256"],
           "planned_hypothesis": planned, "registrations": len(mine)}
    have = _norm(card["hypothesis"])
    logged = [x.get("hypothesis") for x in mine[:-1]] + [planned]
    unknown = len(mine) > 1 and any(h is None for h in logged)
    if unknown or any(_norm(h) != have for h in logged if h is not None):
        if not card.get("hypothesis_changed"):
            raise ValueError("the hypothesis differs from a pre-registered one (first registered: "
                             + repr(first.get("hypothesis", "not logged"))[:200] + ", latest: " + repr(planned)[:200]
                             + "): keep it, or say why it changed in the card's 'hypothesis_changed'")
        out["hypothesis_changed"] = card["hypothesis_changed"]
        out["first_hypothesis"] = first.get("hypothesis") or "not logged"
    out.update(_when(card, proj, first["registered_utc"]))
    return out


def _planning(card, arc, proj: Project) -> dict:
    """How this experiment was planned: its plan records, a pre-registration, or exploratory (with the reason).
    Raises when there is none, or when the hypothesis differs from ANY stored plan of the slug without a reason. The
    first plan is the reference: its time is compared with the run files, and its hypothesis is quoted."""
    rows = arc.db.execute("SELECT id, payload, imported_at FROM records WHERE origin=? AND kind='study' "
                          "AND outcome='planned' ORDER BY imported_at, rowid", (_origin(card),)).fetchall()
    if rows:
        first = rows[0]
        first_hyp = json.loads(first["payload"]).get("hypothesis", "")
        out = {"plan_id": first["id"], "planned_at": first["imported_at"], "planned_hypothesis": first_hyp,
               "plans": len(rows)}
        new = [(h.get("id"), _norm(h.get("text", ""))) for h in card.get("hypotheses") or []]
        changed = False
        for r in rows:
            pp = json.loads(r["payload"])
            old = [(h["id"], _norm(h["text"])) for h in pp.get("hypotheses") or []]
            changed |= _norm(card["hypothesis"]) != _norm(pp.get("hypothesis", "")) or bool(old and old != new)
        if changed:
            if not card.get("hypothesis_changed"):
                raise ValueError("the hypothesis differs from one planned for this slug (first plan: "
                                 + repr(first_hyp) + f", {len(rows)} plan(s) stored): keep the planned one (set only "
                                 "the verdicts), or say why it changed in the card's 'hypothesis_changed'")
            out["hypothesis_changed"] = card["hypothesis_changed"]
        out.update(_when(card, proj, first["imported_at"]))
        return out
    pre = _preregistered(card, proj)
    if pre:
        return pre
    if card.get("exploratory"):
        return {"exploratory": card["exploratory"]}
    raise ValueError(f"plan the experiment first: plan(card) with slug {card['slug']!r}, the question, why, asked_by, "
                     "hypothesis and method, before running; or give the card 'exploratory' with the reason it has "
                     "no expectation yet")


def record(card, artifacts=(), project: Project | None = None):
    """Validate, stamp, write the report and the card, and add one 'study' record to the evidence store.
    artifacts: [(role, path)] extra files to attach (trial tables, figures). Returns (record_id, folder)."""
    proj = project or _project()
    validate(card, proj)
    typed = list(card["using"])
    loaded = loaded_files(proj.root, proj.engine)
    prov = engine_provenance(proj, sorted(set(typed) | set(loaded)))
    if not prov["engine_commit"]:
        raise ValueError("no engine commit: record experiments from a git checkout with at least one commit")
    changed = _porcelain(proj.root, *typed)
    if changed:
        raise ValueError("files in 'using' are modified or untracked (commit them first): "
                         + "; ".join(f"{k} ({v})" for k, v in sorted(changed.items())))
    prov["loaded_files"] = file_states(proj.root, loaded)      # recorded with their state, not refused
    tool_files = tool_inputs(card, proj.root)
    if tool_files:
        prov["tools"] = [{"name": t["name"], "version": t["version"], "files": [str(f) for f in t["files"]]}
                         for t in card["tools"]]
    card = {**card, "using": sorted(set(typed) | set(loaded)), "using_typed": typed}
    issues = engine_issues.load(proj.issues_file)
    prov["engine_issues"] = engine_issues.affected({"kind": "study", "variant": card.get("variant", ""),
                                                    "origin": _origin(card), "provenance": prov}, issues)
    with Archive(proj.db, kinds=proj.kinds) as arc:
        card = {**card, "planning": _planning(card, arc, proj)}
        attrs = any(card.get(k) for k in ("kind", "hypotheses", "requirements", "systems", "topic"))
        if proj.require_attributes or attrs:
            if not card.get("outcome") and card.get("hypotheses"):
                card["outcome"] = "exploratory" if card.get("exploratory") else derive_outcome(card["hypotheses"])
            validate_attributes(card, proj, stage="record")
            card["labels"] = filter_labels(card)
        folder = proj.experiments / card["slug"]
        folder.mkdir(parents=True, exist_ok=True)
        md, js = folder / "EXPERIMENT.md", folder / "experiment.json"
        figs = []
        for role, p in artifacts:                                  # images travel with the report
            p = Path(p)
            if role == "figure" and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".svg"):
                shutil.copyfile(p, folder / p.name)
                figs.append((role, p.name))
            elif role in ("video", "figure"):
                figs.append((role, os.path.relpath(p, folder).replace("\\", "/")))
        md.write_text(report_md(card, prov, figs, issues), encoding="utf-8", newline="\n")
        js.write_text(json.dumps({"card": card, "provenance": prov}, indent=1, default=float), encoding="utf-8",
                      newline="\n")
        metrics = [(r["name"], float(r["value"]), r["unit"], r["conditions"]) for r in card["results"]]
        rid = arc.add("study", card["title"], card, origin=_origin(card), variant=card.get("variant", ""),
                      outcome=card.get("outcome") or card["status"], provenance=prov, metrics=metrics,
                      artifacts=[("report", md), ("card", js), *[("run", proj.root / r["file"]) for r in card["runs"]],
                                 *[(role, Path(p)) for role, p in artifacts], *[("tool-input", p) for p in tool_files]])
    return rid, folder
