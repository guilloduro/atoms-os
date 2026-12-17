"""Staffing: pick a small team of roster profiles for one job, hand every member the original prompt untouched, and
run the team as lead first, members in capped batches, lead last.

The procedure:

1. A staffer (one roster member, named in config) reads the job and *selects only*: 1..n profiles from the roster,
   each with a one-line reason, the lead among them, and the model each runs on. :func:`pick` writes the team sheet
   only if the selection passes :func:`problems`; a sheet that also assigns tasks, inputs, outputs or an order is
   refused, because those are the lead's decisions, made with the team. A sheet whose ``selected_by`` is not the
   configured staffer is refused too.
2. :func:`plan` gives the runs: the lead alone first (it splits the job and writes a plan the others read), the other
   members in batches of at most ``parallel``, then the lead alone again (it puts the results together and makes the
   call). A one-person team is one run.
3. :func:`brief` gives each run's prompt: the member's profile file, the original prompt byte for byte, the team, and
   the shared folder where every member writes as it goes, so a stopped run keeps its work.

The prompt is copied, byte for byte, into its own file next to the sheet (``<sheet>.prompt.txt``); the sheet keeps only
its file name and SHA-256. :func:`problems` (the ``check`` command) and every :func:`brief` re-hash that file and refuse
when it changed. This detects accidental edits and a sheet that drifted from its prompt. It is not a security
boundary: anyone who can write both files can change the prompt and the recorded hash together.

Nothing here starts a model. The caller (an agent harness, a script) runs each brief on the model the sheet names.

Config (``rules.json`` ``"staffing"``)::

    {"staffer": "<member name>", "parallel": 4, "models": ["large"], "default_model": "large"}

``staffer`` is required: a sheet passes only when its ``selected_by`` is that member.

Command line::

    python -m atoms_os.agents.staffing pick  SHEET --prompt-file F --role R --why W [--model M] [--role ...] --lead R
                                             --roster DIR --rules FILE
    python -m atoms_os.agents.staffing check SHEET --roster DIR --rules FILE
    python -m atoms_os.agents.staffing plan  SHEET --rules FILE
    python -m atoms_os.agents.staffing brief SHEET ROLE [--close] --roster DIR --rules FILE
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import sys
from pathlib import Path

SHEET_KEYS = {"prompt_sha256", "prompt_file", "date", "team", "lead", "selected_by"}
MEMBER_KEYS = {"role", "why", "model"}
SELECT_ONLY = ("the staffing step selects the profiles, the lead and each one's model only; the lead decides the tasks, "
               "inputs, outputs, order and checks with the team")
DEFAULTS = {"staffer": None, "parallel": 4, "models": None, "default_model": "default"}


def config(rule_set: dict | None) -> dict:
    return {**DEFAULTS, **((rule_set or {}).get("staffing") or {})}


def sha(data: str | bytes) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


def read_prompt(path) -> str:
    """The prompt file as written: bytes decoded as UTF-8 with no newline translation, so the hash covers every byte."""
    return Path(path).read_bytes().decode("utf-8")


def prompt_path(sheet: dict) -> Path:
    """Where the sheet's prompt copy lives: ``prompt_file``, relative to the sheet's folder."""
    base = Path(sheet["_path"]).parent if sheet.get("_path") else Path.cwd()
    return base / str(sheet.get("prompt_file") or "")


def _prompt_problem(sheet: dict, data: bytes | None) -> str | None:
    if data is None:
        if not sheet.get("prompt_file"):
            return "prompt: missing (no prompt_file)"
        p = prompt_path(sheet)
        if not p.is_file():
            return f"prompt: file {p.name} missing"
        data = p.read_bytes()
    if not data.strip():
        return "prompt: missing (empty)"
    if sheet.get("prompt_sha256") != sha(data):
        return "prompt: changed after it was copied (SHA-256 differs); the team gets the original words"
    return None


def prompt_text(sheet: dict) -> str:
    """The original prompt, re-hashed against the sheet's SHA-256. Raises ValueError if it is missing or changed."""
    problem = _prompt_problem(sheet, None)
    if problem:
        raise ValueError(f"{problem}; refusing to brief")
    return prompt_path(sheet).read_bytes().decode("utf-8")


def load(path) -> dict:
    sheet = json.loads(Path(path).read_text(encoding="utf-8"))
    sheet["_path"] = str(Path(path).resolve())
    return sheet


def problems(sheet: dict, members: dict, cfg: dict, prompt_bytes: bytes | None = None) -> list[str]:
    """Every rule a team sheet must pass. Returns the problems (empty = fine). The prompt copy is read and re-hashed,
    unless ``prompt_bytes`` gives the bytes to check (used by :func:`pick` before anything is written)."""
    out = []
    models = cfg["models"]
    problem = _prompt_problem(sheet, prompt_bytes)
    if problem:
        out.append(problem)
    staffer = cfg.get("staffer")
    if not staffer:
        out.append("staffer: not configured (rules.json staffing.staffer); only the configured staffer selects")
    else:
        if members and staffer not in members:
            out.append(f"staffer {staffer}: not on the roster")
        if sheet.get("selected_by") != staffer:
            out.append(f"selected_by {sheet.get('selected_by')!r}: only the configured staffer ({staffer}) selects")
    extra = set(sheet) - SHEET_KEYS - {"_path"}
    if extra:
        out.append(f"sheet: fields {sorted(extra)} not allowed: {SELECT_ONLY}")
    team = sheet.get("team") or []
    names = [m.get("role") for m in team]
    if not team:
        out.append("team: empty; select the profiles the job needs (1 to n)")
    if len(set(names)) != len(names):
        out.append("team: a role appears twice")
    for m in team:
        r = m.get("role")
        if set(m) - MEMBER_KEYS:
            out.append(f"team {r}: fields {sorted(set(m) - MEMBER_KEYS)} not allowed: {SELECT_ONLY}")
        if r not in members or members[r].get("kind") != "agent":
            out.append(f"team {r}: not an agent on the roster")
        if len(str(m.get("why") or "").strip()) < 15:
            out.append(f"team {r}: 'why' missing (one line: the part of this job this profile owns)")
        if models is not None and m.get("model", cfg["default_model"]) not in models:
            out.append(f"team {r}: model {m.get('model')!r} must be one of {list(models)}")
    lead = lead_of(sheet)
    if team and not lead:
        out.append("lead: missing; name the member who splits the job and makes the call")
    elif lead and lead not in names:
        out.append(f"lead {lead}: not a member of the team")
    return out


def lead_of(sheet: dict) -> str | None:
    """The team's lead: the sheet's ``lead``, or the only member of a one-person team."""
    team = [m["role"] for m in sheet.get("team") or []]
    return sheet.get("lead") or (team[0] if len(team) == 1 else None)


def model_of(sheet: dict, role: str, cfg: dict) -> str:
    return next((m.get("model") or cfg["default_model"] for m in sheet["team"] if m["role"] == role), cfg["default_model"])


def plan(sheet: dict, parallel: int) -> list[list[str]]:
    """The order of runs: lead, the other members in batches of at most ``parallel``, lead again."""
    lead = lead_of(sheet)
    others = [m["role"] for m in sheet["team"] if m["role"] != lead]
    if not others:
        return [[lead]]
    return [[lead]] + [others[i:i + parallel] for i in range(0, len(others), parallel)] + [[lead]]


def work_dir(sheet_path) -> Path:
    """Where the team writes as it goes: a folder next to the sheet, with the sheet's name."""
    return Path(sheet_path).with_suffix("")


def _slug(name: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-")


def pick(sheet_path, prompt_file, team, lead, members: dict, cfg: dict, by: str | None = None, today=None) -> list[str]:
    """Write the sheet and its prompt copy when the selection passes the rules; returns the problems (empty: written).
    team: iterable of (role, why[, model]). by: who selected (default: the configured staffer)."""
    data = Path(prompt_file).read_bytes()
    data.decode("utf-8")  # the prompt must be UTF-8 text; raises otherwise
    sheet_path = Path(sheet_path)
    sheet = {"prompt_file": sheet_path.stem + ".prompt.txt", "prompt_sha256": sha(data),
             "date": today or _dt.datetime.now(_dt.timezone.utc).date().isoformat(),
             "team": [{"role": t[0], "why": t[1], "model": (t[2] if len(t) > 2 and t[2] else cfg["default_model"])}
                      for t in team],
             "lead": lead or (team[0][0] if len(team) == 1 else None),
             "selected_by": by or cfg["staffer"] or "unknown"}
    p = problems(sheet, members, cfg, prompt_bytes=data)
    if not p:
        sheet_path.parent.mkdir(parents=True, exist_ok=True)
        (sheet_path.parent / sheet["prompt_file"]).write_bytes(data)
        sheet_path.write_text(json.dumps(sheet, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return p


def brief(sheet: dict, role: str, members: dict, cfg: dict, roster_dir=None, close: bool = False) -> str:
    """One run's prompt. The original prompt goes in untouched; the brief is refused if the prompt file is missing or
    no longer matches the sheet's SHA-256."""
    prompt = prompt_text(sheet)
    team = [m["role"] for m in sheet["team"]]
    lead = lead_of(sheet)
    if role not in team:
        raise ValueError(f"{role} is not on this team sheet")
    if close and role != lead:
        raise ValueError(f"{role} is not the lead; only the lead closes")
    folder = work_dir(sheet.get("_path") or "team-sheet.json")
    notes = folder / f"{_slug(role)}.md"
    lead_notes = folder / f"{_slug(lead)}.md"
    profile = (Path(roster_dir) / members[role]["file"]) if roster_dir else members[role]["file"]
    roster_lines = [f"- {r}{' (LEAD)' if r == lead else ''}: {members[r].get('role', '')} (picked because: {x['why']})"
                    for r, x in ((x["role"], x) for x in sheet["team"])]
    if len(team) == 1:
        you = f"You are {role}, the only member and so the lead of this team."
        how = (f"Do the whole job and make the call the prompt asks for. Write {notes} as you go: your plan at the top, "
               "then your work, checks and results as they happen, and the answer at the end.")
    elif role == lead and close:
        you = f"You are {role}, the LEAD of this team. The members have finished; this is your closing run."
        how = (f"Read every file in {folder}. Check the results against each other (same inputs, units and model; no gaps "
               "between parts), run an independent check where the answer turns on a number, settle conflicts, and make "
               f"the call. End {lead_notes} with a section 'Answer': the answer, who did what, each check with its "
               "actual result, open items.")
    elif role == lead:
        you = f"You are {role}, the LEAD of this team. You run now, before the others, and again at the end."
        how = (f"Split the job into parts and give each member its part: what it must produce, what it needs from whom, "
               f"and the check that proves it. Write that plan at the top of {lead_notes} now (the members read it), "
               f"then do your own part in the same file. The members run after you, at most {cfg['parallel']} at a time.")
    else:
        you = f"You are {role} on this team. The lead is {lead}: it decided who works on what."
        how = (f"Read the lead's plan in {lead_notes} first. Do the part it gave you; if it gave you nothing or you see a "
               f"better split, say why at the top of your notes. Write {notes} as you go (a stopped run keeps what is written).")
    return "\n".join([
        f"{you} Team sheet: {sheet.get('_path', '')}.",
        f"Read your profile first: {profile}.",
        "",
        "The original prompt, word for word (nothing added, removed or changed):",
        "<<<",
        prompt,
        ">>>",
        "",
        "The team:",
        *roster_lines,
        "",
        how,
        "Rules: question the requirement before building; look for what already exists; cite what you opened and label "
        "the rest unverified; no invented numbers; report checks with their actual results."])


def _args(argv, flag):
    return [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == flag]


def main(argv=None) -> int:
    from .roster import roster
    from .routing import load_rules
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd, sheet_path, rest = argv[0], argv[1], argv[2:]
    cfg = config(load_rules(_args(rest, "--rules")[0]) if _args(rest, "--rules") else None)
    members = roster(_args(rest, "--roster")[0]) if _args(rest, "--roster") else {}
    if cmd == "pick":
        team = []  # each --role starts a member; the --why and --model after it belong to it
        for i, a in enumerate(rest[:-1]):
            if a == "--role":
                team.append([rest[i + 1], "", None])
            elif a in ("--why", "--model") and team:
                team[-1][1 if a == "--why" else 2] = rest[i + 1]
        p = pick(sheet_path, _args(rest, "--prompt-file")[0], [tuple(t) for t in team],
                 (_args(rest, "--lead") or [None])[0], members, cfg, by=(_args(rest, "--by") or [None])[0])
        print(f"OK: wrote {sheet_path}" if not p else "\n".join("PROBLEM: " + x for x in p))
        return 1 if p else 0
    sheet = load(sheet_path)
    if cmd == "check":
        p = problems(sheet, members, cfg)
        print("OK: team sheet passes" if not p else "\n".join("PROBLEM: " + x for x in p))
        return 1 if p else 0
    if cmd == "plan":
        for i, batch in enumerate(plan(sheet, cfg["parallel"]), 1):
            print(f"run {i}: " + " + ".join(f"{r} [{model_of(sheet, r, cfg)}]" for r in batch))
        return 0
    if cmd == "brief":
        if not rest or rest[0].startswith("--"):
            print("brief needs the role right after the sheet: brief SHEET ROLE [--close] ...")
            return 2
        roster_dir = (_args(rest, "--roster") or [None])[0]
        print(brief(sheet, rest[0], members, cfg, roster_dir, close="--close" in rest))
        return 0
    print(f"unknown command {cmd}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
