"""The roster: one Markdown file per member (a person or an agent). The files are the truth; nothing is cached.

A member file starts with front matter of plain ``key: value`` lines (lists as ``[a, b]``), then free text. Everything
after a ``## Memory`` heading is the member's memory: lessons appended from feedback, read back into its prompt by
whatever runs the agent. Hiring means writing such a file (:func:`hire`); new agents start with status ``probation``.
What probation restricts is enforced by the queue (:mod:`atoms_os.agents.workqueue`); :func:`workqueue.standing` says
when enough scored work exists to end it (``rules.json`` ``probation``). Ending it is a person editing the status line.

Required keys: id, seq, name, kind (human | agent), role, department, reports_to (a member name or ``none``), status
(active | probation), born, why (the reason this member exists), can (permissions from ``PERMISSIONS``, e.g.
``[approve, classify]``). Agents also need ``model`` and ``effort``. :func:`check_roster` enforces these and that every
reporting chain ends at a person.
"""
from __future__ import annotations

import datetime as _dt
import re
from pathlib import Path

from . import staff_id

REQUIRED = ("id", "seq", "name", "kind", "role", "department", "reports_to", "status", "born", "why", "can")
EFFORTS = ("low", "medium", "high")
STATUSES = ("active", "probation")
# What a ``can`` entry may say. Anything else is a typo or an invented power, and the roster check flags it.
#   approve   approve, reject, accept, rework, release (also needs a person listed in approval.approvers)
#   classify  re-classify a request
#   reassign  change a request's assignee, kind, model, effort or priority (values checked against rules.json)
#   claim     claim a request the rules routed to you
#   claim:*, claim:<kind>   claim any request, or any request of that kind, whoever it was routed to
PERMISSIONS = ("approve", "classify", "reassign", "claim")


class Refused(Exception):
    """A rule said no. The message says which rule."""


def parse_front(text: str) -> tuple[dict, str]:
    """Front matter of a roster file: ``key: value`` lines, lists as ``[a, b]``. No other syntax."""
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text.replace("\r\n", "\n"), re.S)
    if not m:
        raise ValueError("roster file without front matter")
    meta: dict = {}
    for line in m.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        k, _, v = line.partition(":")
        v = v.strip()
        meta[k.strip()] = [x.strip() for x in v[1:-1].split(",") if x.strip()] if v.startswith("[") else v
    return meta, m.group(2)


def roster(path) -> dict[str, dict]:
    """Every member, read from ``<path>/*.md``, keyed by name."""
    out = {}
    for f in sorted(Path(path).glob("*.md")):
        meta, body = parse_front(f.read_text(encoding="utf-8"))
        meta["file"] = f.name
        meta["memory"] = body.split("## Memory", 1)[1].strip() if "## Memory" in body else ""
        out[meta["name"]] = meta
    return out


def unknown_permissions(can, kinds=None) -> list[str]:
    """Entries of a ``can`` list that are not permissions (see ``PERMISSIONS``). kinds: the rules' request kinds, so
    ``claim:<kind>`` is checked too (None = any kind name)."""
    bad = []
    for p in can or []:
        if p in PERMISSIONS or p == "claim:*":
            continue
        if p.startswith("claim:") and (re.fullmatch(r"[A-Za-z0-9_-]+", p[6:]) and (kinds is None or p[6:] in kinds)):
            continue
        bad.append(p)
    return bad


def check_roster(members: dict, departments=None, models=None, kinds=None) -> list[str]:
    """Rules every roster must satisfy. Returns a list of problems (empty = fine).

    departments: allowed department ids (None = not checked). models: allowed agent models (None = any non-empty).
    kinds: request kinds for ``claim:<kind>`` permissions (None = any)."""
    problems, ids, seqs = [], {}, {}
    for name, m in members.items():
        if m.get("status") not in STATUSES:
            problems.append(f"{name}: status must be one of {list(STATUSES)}")
        can = m.get("can", [])
        if not isinstance(can, list):
            problems.append(f"{name}: can must be a list like [claim, classify]")
        elif unknown_permissions(can, kinds):
            problems.append(f"{name}: unknown permission(s) {unknown_permissions(can, kinds)}; known: "
                            f"{list(PERMISSIONS)}, claim:*, claim:<kind>")
        for key in REQUIRED:
            if key not in m:
                problems.append(f"{name}: missing {key}")
        if m.get("id") in ids:
            problems.append(f"{name}: id {m['id']} also used by {ids[m['id']]}")
        ids[m.get("id")] = name
        if not (len(str(m.get("id", ""))) == 8 and staff_id.damm_valid(m.get("id", ""))):
            problems.append(f"{name}: id {m.get('id')} is not an 8-digit staff number with a valid check digit")
        if m.get("seq") in seqs:
            problems.append(f"{name}: hiring number {m['seq']} also used by {seqs[m['seq']]}")
        seqs[m.get("seq")] = name
        if departments is not None and m.get("department") not in departments:
            problems.append(f"{name}: unknown department {m.get('department')}")
        if m.get("kind") not in ("human", "agent"):
            problems.append(f"{name}: kind must be human or agent")
        if m.get("kind") == "agent":
            model_ok = bool(m.get("model")) and (models is None or m.get("model") in models)
            if not model_ok or m.get("effort") not in EFFORTS:
                problems.append(f"{name}: an agent needs a model{' from ' + str(list(models)) if models else ''} "
                                f"and effort low/medium/high")
    for name in members:  # every chain of 'reports_to' ends at a person, without loops
        seen, cur = set(), name
        while members.get(cur, {}).get("reports_to", "none") != "none":
            if cur in seen:
                problems.append(f"{name}: reporting loop through {cur}")
                break
            seen.add(cur)
            cur = members[cur]["reports_to"]
            if cur not in members:
                problems.append(f"{name}: reports to unknown member {cur}")
                break
        else:
            if members.get(cur, {}).get("kind") != "human":
                problems.append(f"{name}: top of the chain is not a person")
    return problems


def next_staff_number(members: dict, key: bytes) -> tuple[int, str]:
    """(sequence number, staff number) for the next hire: Feistel permutation + Damm check digit."""
    seq = max((int(m["seq"]) for m in members.values()), default=-1) + 1
    number = staff_id.staff_number(seq, key)
    if number in {m["id"] for m in members.values()}:  # impossible for one key (a bijection); guards a changed key
        raise Refused(f"staff number {number} already exists: the id key changed")
    return seq, number


def slug(name: str) -> str:
    """The file name stem of a member: lower case, runs of other characters become one hyphen."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def hire(path, name, role, department, reports_to, why, can, key: bytes, model=None, effort="medium", body="",
         kind="agent", today=None, rules=None) -> str:
    """Hiring = writing the member's file. New agents start on probation. Returns the staff number.

    Refused, with nothing written, when: the name or its file name (``slug``) is taken; ``reports_to`` is not on the
    roster; a front-matter field is not one line; ``can`` holds an unknown permission; an agent has no model (none
    given and no ``default_model`` in ``rules``), or a model or effort the rules do not list. After writing, the
    roster check runs; if the new file adds a problem, the file is removed and the hire refused."""
    members = roster(path)
    can = list(can)
    fields = {"name": name, "role": role, "department": department, "reports_to": reports_to, "why": why,
              "kind": kind, "effort": effort, "model": model or ""}
    for k, v in list(fields.items()) + [("can", x) for x in can]:
        if not isinstance(v, str) or "\n" in v or "\r" in v or (k != "model" and not v.strip()):
            raise Refused(f"{k} must be one line of text, got {v!r}")
    if any(c in x for x in can for c in ",[]"):
        raise Refused(f"permissions are single words: {can}")
    stem = slug(name)
    if not stem:
        raise Refused(f"{name!r} gives an empty file name")
    if name in members:
        raise Refused(f"{name} is already on the roster")
    target = Path(path) / f"{stem}.md"
    clash = next((n for n, m in members.items() if slug(n) == stem or m["file"].lower() == target.name), None)
    if clash or target.exists():
        raise Refused(f"{name} would be written to {target.name}, already used by {clash or 'another file'}")
    if reports_to not in members:
        raise Refused(f"{reports_to} is not on the roster")
    if kind not in ("human", "agent"):
        raise Refused("kind must be human or agent")
    rules = rules or {}
    kinds = set(rules["kinds"]) if rules.get("kinds") else None
    if unknown_permissions(can, kinds):
        raise Refused(f"unknown permission(s) {unknown_permissions(can, kinds)}; known: {list(PERMISSIONS)}, "
                      "claim:*, claim:<kind>")
    models = rules.get("models")
    if kind == "agent":
        model = model or rules.get("default_model")
        if not model:
            raise Refused("an agent needs a model: give one, or set default_model in rules.json")
        if models is not None and model not in models:
            raise Refused(f"model {model!r} is not in rules.json models {list(models)}")
        allowed_efforts = tuple(rules.get("efforts") or EFFORTS)
        if effort not in allowed_efforts:
            raise Refused(f"effort {effort!r} must be one of {list(allowed_efforts)}")
    departments = {d["id"] for d in rules["departments"]} if rules.get("departments") else None
    before = set(check_roster(members, departments, models, kinds))
    seq, number = next_staff_number(members, key)
    born = today or _dt.datetime.now(_dt.timezone.utc).date().isoformat()
    agent_lines = f"model: {model}\neffort: {effort}\n" if kind == "agent" else ""
    text = (f"---\nid: {number}\nseq: {seq}\nname: {name}\nkind: {kind}\nrole: {role}\ndepartment: {department}\n"
            f"reports_to: {reports_to}\n{agent_lines}status: {'probation' if kind == 'agent' else 'active'}\n"
            f"born: {born}\nwhy: {why}\ncan: [{', '.join(can)}]\n---\n\n# {name}: {role}\n\n{body}\n\n## Memory\n")
    with open(target, "x", encoding="utf-8", newline="\n") as fh:  # "x": never overwrite a file that appeared meanwhile
        fh.write(text)
    new = sorted(set(check_roster(roster(path), departments, models, kinds)) - before)
    if new:
        target.unlink()
        raise Refused("the roster check refused this hire: " + "; ".join(new))
    return number


def remember(path, name: str, line: str) -> None:
    """Append one lesson to a member's memory (the end of their roster file). Feedback becomes memory."""
    f = Path(path) / roster(path)[name]["file"]
    f.write_text(f.read_text(encoding="utf-8").rstrip("\n") + f"\n- {line}\n", encoding="utf-8")


def allowed(member: dict, permission: str, kind: str | None = None) -> bool:
    """True when the member's ``can`` list grants ``permission`` (``claim:*`` or ``claim:<kind>`` for claims)."""
    can = member.get("can", [])
    if permission == "claim":
        return "claim:*" in can or f"claim:{kind}" in can
    return permission in can
