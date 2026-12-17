"""The request queue: language models write requests and results; deterministic code decides everything else.

Who may do what, which state a request may move to, who it goes to and with which model, the order of work and the
log are plain code with tests. A model never approves, routes or changes state on its own authority.

States and transitions (fixed; see ``TRANSITIONS``)::

    new -> classified -> approved -> doing -> review -> done
                 \\          \\                  \\-> doing (rework)
                  \\-> rejected  \\-> rejected       \\-> rejected
    doing -> approved (release: a claim nobody works on goes back to ready)

Rules enforced in :func:`act`, each inside one ``BEGIN IMMEDIATE`` transaction (read, check and write together, so
two workers cannot both pass a check before either writes):

* approve, reject, accept, rework and release: only a person (kind ``human``) listed in ``rules.json``
  ``approval.approvers`` who also holds the ``approve`` permission. No agent can accept work, its own or anyone's;
* nothing can be claimed until an ``approve`` event for that request is in the log: forcing the status column to
  ``approved`` behind the queue's back is not enough;
* claim: the routed assignee holding ``claim``, or a member holding ``claim:*`` or ``claim:<kind>``;
* submit: only the current assignee (the member holding the claim);
* reassign: the ``reassign`` permission; the new values must come from the rules (assignee on the roster, kind in
  ``kinds``, model in ``models``, effort in ``efforts``, priority an integer inside ``priority.range``);
* probation: an agent whose roster status is ``probation`` claims only what the rules routed to it (its ``claim:*``
  and ``claim:<kind>`` grants are ignored) and may not reassign. Its results go to review and wait for a listed human
  approver, like everyone's;
* reject, rework and release need a reason (``note``), so the worker knows what to change;
* the status only moves from the state that was just checked (a compare-and-set update).

The event log is append-only (SQLite triggers refuse UPDATE and DELETE) and hash-chained:
``hash = sha256(canonical JSON of [prev_hash, request_id, time, actor, action, detail])``, so text cannot move from one
field to the next without changing the hash. :func:`verify_log` recomputes it, incrementally from the last stored
checkpoint by default. This is tamper-evident, not tamper-proof: anyone who can write the file can drop the triggers
and rebuild the whole chain. The log lives in the same database as the requests because each state change and its
event must commit in the same transaction; :func:`anchor_head` copies the verified head hash into the project ledger
(:mod:`atoms_os.ledger`) as an outside witness.

Work order: Smith's rule (weighted shortest processing time), see :func:`order_queue`.

Location: the ``path`` argument, else ``ATOMS_AGENTS_DB``, else ``.atoms/agents.sqlite`` under the working directory.
Keep the live database out of folders a sync client copies while it is open: a copy taken mid-transaction can be
corrupt. Use :func:`backup` for consistent copies.
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import hashlib
import json
import os
import sqlite3
from pathlib import Path

from .roster import Refused, allowed
from .routing import approvers, clamp_priority, classify, efforts, priority_range

ENV_DB = "ATOMS_AGENTS_DB"
GENESIS = "genesis"
STATES = ("new", "classified", "approved", "doing", "review", "done", "rejected")
OPEN = ("new", "classified", "approved", "doing", "review")
# action -> (states it may start from, state it leads to (None = unchanged), permission needed (None = any member))
TRANSITIONS = {
    "classify": ({"new", "classified"}, "classified", "classify"),
    "approve": ({"classified"}, "approved", "approve"),
    "reject": ({"new", "classified", "approved", "review"}, "rejected", "approve"),
    "claim": ({"approved"}, "doing", "claim"),        # routed assignee with 'claim', or claim:* / claim:<kind>
    "submit": ({"doing"}, "review", None),            # the current assignee only
    "accept": ({"review"}, "done", "approve"),
    "rework": ({"review"}, "doing", "approve"),
    "release": ({"doing"}, "approved", "approve"),
    "reassign": (set(OPEN), None, "reassign"),
    "comment": (set(STATES), None, None),
}
# Actions that need a person listed in approval.approvers (kind human) holding 'approve'.
APPROVER_ACTIONS = ("approve", "reject", "accept", "rework", "release")
NEEDS_REASON = ("reject", "rework", "release")
REASSIGNABLE = ("assignee", "model", "effort", "priority", "kind")
ORG = "ORG"  # request id of organisation-level events (hires, rule changes)
PRIORITY_WORDS = {5: "Now", 4: "High", 3: "Normal", 2: "Low", 1: "Someday"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
  id TEXT PRIMARY KEY, created TEXT NOT NULL, by TEXT NOT NULL, title TEXT NOT NULL, text TEXT NOT NULL,
  source TEXT NOT NULL, kind TEXT, assignee TEXT, model TEXT, effort TEXT, priority INTEGER,
  status TEXT NOT NULL CHECK (status IN ('new','classified','approved','doing','review','done','rejected')),
  result TEXT);
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL, time TEXT NOT NULL, actor TEXT NOT NULL,
  action TEXT NOT NULL, detail TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
  BEGIN SELECT RAISE(ABORT, 'the event log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
  BEGIN SELECT RAISE(ABORT, 'the event log is append-only'); END;
CREATE TABLE IF NOT EXISTS feedback (
  request_id TEXT NOT NULL, member TEXT NOT NULL, by TEXT NOT NULL, score INTEGER NOT NULL CHECK (score BETWEEN 1 AND 5),
  note TEXT NOT NULL, time TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS artifacts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL, time TEXT NOT NULL, by TEXT NOT NULL,
  kind TEXT NOT NULL, label TEXT NOT NULL, ref TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS checkpoints (seq INTEGER PRIMARY KEY, hash TEXT NOT NULL, n INTEGER NOT NULL, verified_at TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS checkpoints_no_update BEFORE UPDATE ON checkpoints
  BEGIN SELECT RAISE(ABORT, 'checkpoints are append-only'); END;
CREATE TRIGGER IF NOT EXISTS checkpoints_no_delete BEFORE DELETE ON checkpoints
  BEGIN SELECT RAISE(ABORT, 'checkpoints are append-only'); END;
CREATE INDEX IF NOT EXISTS events_by_request ON events (request_id);
CREATE INDEX IF NOT EXISTS events_by_time ON events (time);
CREATE INDEX IF NOT EXISTS requests_by_assignee ON requests (assignee, status);
CREATE INDEX IF NOT EXISTS artifacts_by_request ON artifacts (request_id);
"""


def now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def default_db() -> Path:
    return Path(os.environ.get(ENV_DB) or Path.cwd() / ".atoms" / "agents.sqlite")


def connect(path=None, timeout: float = 10) -> sqlite3.Connection:
    path = Path(path) if path else default_db()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=timeout)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


# ---------------------------------------------------------------- the log

def _event_hash(prev, request_id, time, actor, action, detail) -> str:
    """sha256 of the fields as canonical JSON: an unambiguous encoding, so no text can move between fields."""
    blob = json.dumps([prev, request_id, time, actor, action, detail], ensure_ascii=False, separators=(",", ":"),
                      sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _log(con, request_id, actor, action, detail, time=None) -> None:
    """Append one event. Must run inside an open transaction (the caller's _tx)."""
    time = time or now()
    row = con.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    prev = row["hash"] if row else GENESIS
    d = json.dumps(detail, sort_keys=True, ensure_ascii=False)
    con.execute("INSERT INTO events (request_id, time, actor, action, detail, prev_hash, hash) VALUES (?,?,?,?,?,?,?)",
                (request_id, time, actor, action, d, prev, _event_hash(prev, request_id, time, actor, action, d)))


@contextlib.contextmanager
def _tx(con):
    """One locked transaction for read, check and write together. BEGIN IMMEDIATE takes the write lock first, so
    concurrent request changes serialize before either worker writes."""
    con.execute("BEGIN IMMEDIATE")
    try:
        yield
        con.commit()
    except BaseException:
        con.rollback()
        raise


def verify_log(con, full: bool = False) -> tuple[bool, int]:
    """Recompute the hash chain. Returns ``(True, n)`` when all n events check out, else ``(False, n)`` where n is the
    number of valid events before the first broken one (the convention of :func:`atoms_os.ledger.verify`).

    Incremental by default: start from the last stored checkpoint (a verified head), check only newer events, then
    store a new checkpoint. If the checkpointed event is gone or its hash changed, fall back to a full check, which
    says where the log breaks. ``full=True`` starts from genesis and also checks every stored checkpoint, so events
    cut from the end below a checkpoint are caught. Limits: an edit below the last checkpoint is only seen by the full
    check (run it periodically); events cut after the last checkpoint, or a log rebuilt together with its checkpoints,
    are only seen by comparing with a head kept outside the database (:func:`anchor_head`)."""
    cp = None if full else con.execute("SELECT seq, hash, n FROM checkpoints ORDER BY seq DESC LIMIT 1").fetchone()
    if cp:
        row = con.execute("SELECT hash FROM events WHERE seq=?", (cp["seq"],)).fetchone()
        if row is None or row["hash"] != cp["hash"]:
            return verify_log(con, full=True)
    witnesses = {} if cp else {c["seq"]: c["hash"] for c in con.execute("SELECT seq, hash FROM checkpoints")}
    prev, n, last = (cp["hash"], cp["n"], cp["seq"]) if cp else (GENESIS, 0, 0)
    for e in con.execute("SELECT * FROM events WHERE seq > ? ORDER BY seq", (last,)).fetchall():
        if e["prev_hash"] != prev or e["hash"] != _event_hash(prev, e["request_id"], e["time"], e["actor"],
                                                              e["action"], e["detail"]):
            return False, n
        if e["seq"] in witnesses and witnesses.pop(e["seq"]) != e["hash"]:
            return False, n
        prev, n, last = e["hash"], n + 1, e["seq"]
    if witnesses:  # a checkpoint names an event that is no longer in the log: the tail was cut
        return False, n
    if last and (not cp or last > cp["seq"]):
        with _tx(con):
            con.execute("INSERT OR IGNORE INTO checkpoints (seq, hash, n, verified_at) VALUES (?,?,?,?)",
                        (last, prev, n, now()))
    return True, n


def head(con) -> str:
    row = con.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    return row["hash"] if row else GENESIS


def anchor_head(con, ledger_db=None) -> int | None:
    """Write the queue log's verified head hash into the project ledger (:mod:`atoms_os.ledger`), a separate
    hash-chained file, so a later rewrite of the whole queue log can be detected by comparing heads. Refuses to anchor
    a broken chain. Idempotent per head (returns ``None`` if this head was already anchored)."""
    from atoms_os import ledger
    ok, n = verify_log(con, full=True)
    if not ok:
        raise Refused(f"the queue log is broken after {n} valid events; not anchoring it")
    h = head(con)
    return ledger.emit("atoms_os.agents", "anchor", "agents queue", f"queue log head after {n} events",
                       detail={"head": h, "events": n}, source_key=f"agents-head:{h}", db=ledger_db, mirror=False)


# ---------------------------------------------------------------- requests

def _member(name, members):
    if name not in members:
        raise Refused(f"{name} is not on the roster")
    return members[name]


def add_request(con, by, title, text, source, members, rule_set, time=None) -> str:
    """Anyone on the roster (person or agent) can ask. The rules classify it at once; the classify event names the
    rules version that routed it."""
    m = _member(by, members)
    if not title.strip() or not text.strip():
        raise Refused("a request needs a title and a text")
    time = time or now()
    with _tx(con):
        n = con.execute("SELECT COUNT(*) FROM requests").fetchone()[0] + 1
        rid = f"RQ-{n:04d}"
        con.execute("INSERT INTO requests (id, created, by, title, text, source, status) VALUES (?,?,?,?,?,?, 'new')",
                    (rid, time, by, title.strip(), text.strip(), source))
        _log(con, rid, by, "create", {"title": title.strip(), "source": source}, time)
        c = classify(title + "\n" + text, m["kind"], rule_set)
        con.execute("UPDATE requests SET kind=?, assignee=?, model=?, effort=?, priority=?, status='classified' WHERE id=?",
                    (c["kind"], c["assignee"], c["model"], c["effort"], c["priority"], rid))
        _log(con, rid, f"rules.json v{rule_set['version']}", "classify", c, time)
    return rid


def _on_probation(member: dict) -> bool:
    return member.get("kind") == "agent" and member.get("status") == "probation"


def _check_claim(r, actor, who) -> None:
    """The routed assignee holding 'claim', or a member holding claim:* / claim:<kind> (not on probation)."""
    can = who.get("can", [])
    if r["assignee"] == actor and "claim" in can:
        return
    if allowed(who, "claim", r["kind"]):
        if _on_probation(who):
            raise Refused(f"{actor} is on probation: it claims only requests routed to it ({r['id']} is routed to "
                          f"{r['assignee']}); its claim:* / claim:<kind> grants apply after probation")
        return
    if "claim" in can:
        raise Refused(f"{actor} may not claim {r['id']}: it is routed to {r['assignee']}; claiming another member's "
                      f"request needs claim:* or claim:{r['kind']}")
    raise Refused(f"{actor} may not claim (needs 'claim' for requests routed to it, or claim:* / claim:<kind>)")


def _reassign_changes(detail: dict, members: dict, rule_set: dict) -> dict:
    """The fields a reassign changes, each checked against the rules. Refuses anything the rules do not allow."""
    changes = {k: detail[k] for k in REASSIGNABLE if k in detail}
    if not changes:
        raise Refused(f"reassign changes nothing: give one of {', '.join(REASSIGNABLE)}")
    if "assignee" in changes:
        _member(changes["assignee"], members)
    if "kind" in changes and changes["kind"] not in rule_set["kinds"]:
        raise Refused(f"kind {changes['kind']!r} is not in rules.json kinds {list(rule_set['kinds'])}")
    if "model" in changes:
        models = rule_set.get("models")
        if not models:
            raise Refused("rules.json lists no models, so a model cannot be reassigned")
        if changes["model"] not in models:
            raise Refused(f"model {changes['model']!r} is not in rules.json models {list(models)}")
    if "effort" in changes and changes["effort"] not in efforts(rule_set):
        raise Refused(f"effort {changes['effort']!r} must be one of {list(efforts(rule_set))}")
    if "priority" in changes:
        lo, hi = priority_range(rule_set)
        v = changes["priority"]
        ok = (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, str) and v.strip().lstrip("-").isdigit())
        if not ok or not lo <= int(v) <= hi:
            raise Refused(f"priority must be an integer from {lo} to {hi}, got {v!r}")
        changes["priority"] = int(v)
    return changes


def act(con, request_id, action, actor, members, rule_set, time=None, **detail) -> str:
    """Move a request through its life. Every rule is checked here, in one locked transaction; every move is logged.
    Returns the request's state afterwards. The rules are listed in this module's docstring."""
    if action not in TRANSITIONS:
        raise Refused(f"unknown action {action}")
    starts, goes_to, permission = TRANSITIONS[action]
    who = _member(actor, members)
    names = approvers(rule_set)
    with _tx(con):
        r = con.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone()
        if r is None:
            raise Refused(f"no request {request_id}")
        if r["status"] not in starts:
            raise Refused(f"{action} is not possible while the request is {r['status']}")
        if action in APPROVER_ACTIONS:
            if who["kind"] != "human" or actor not in names or not allowed(who, permission):
                if action == "approve":
                    raise Refused(f"only {' or '.join(names)} approves work: every request waits for that approval, "
                                  "whoever created it")
                raise Refused(f"{actor} may not {action}: only a listed human approver ({' or '.join(names)}) "
                              "holding 'approve' may")
        elif action == "claim":
            _check_claim(r, actor, who)
            if not con.execute("SELECT 1 FROM events WHERE request_id=? AND action='approve'", (request_id,)).fetchone():
                raise Refused(f"{request_id} has no logged approval: work starts only after "
                              f"{' or '.join(names)} approves")
        elif permission is not None:
            if not allowed(who, permission):
                raise Refused(f"{actor} may not {action} (needs '{permission}')")
            if action == "reassign" and _on_probation(who):
                raise Refused(f"{actor} is on probation and may not reassign")
        if action == "submit" and r["assignee"] != actor:
            raise Refused(f"only {r['assignee']}, who holds the claim, submits a result for {request_id}")
        if action in NEEDS_REASON and not str(detail.get("note", "")).strip():
            raise Refused(f"{action} needs a reason (note), so the worker knows what to change")
        if action == "claim":
            con.execute("UPDATE requests SET assignee=? WHERE id=?", (actor, request_id))
        if action == "reassign":
            changes = _reassign_changes(detail, members, rule_set)
            for k, v in changes.items():  # k comes from the fixed REASSIGNABLE tuple, never from the caller
                con.execute(f"UPDATE requests SET {k}=? WHERE id=?", (v, request_id))
        if action == "submit":
            con.execute("UPDATE requests SET result=? WHERE id=?", (detail.get("result", ""), request_id))
        if goes_to:  # only from the state just checked
            moved = con.execute("UPDATE requests SET status=? WHERE id=? AND status=?", (goes_to, request_id, r["status"]))
            if moved.rowcount != 1:
                raise Refused(f"{request_id} changed while {action} was being checked")
        _log(con, request_id, actor, action, detail, time)
    return goes_to or r["status"]


def feedback(con, request_id, by, score, note, members, roster_path=None, time=None) -> None:
    """A person scores finished work (1 to 5). With ``roster_path`` the note is appended to the worker's memory."""
    if _member(by, members)["kind"] != "human":
        raise Refused("feedback comes from a person")
    with _tx(con):
        r = con.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone()
        if r is None or r["status"] != "done":
            raise Refused("feedback is given on finished (done) requests")
        con.execute("INSERT INTO feedback VALUES (?,?,?,?,?,?)", (request_id, r["assignee"], by, int(score), note, time or now()))
        _log(con, request_id, by, "feedback", {"member": r["assignee"], "score": int(score), "note": note}, time)
    if roster_path is not None and note.strip():
        from .roster import remember
        remember(roster_path, r["assignee"], f"{(time or now())[:10]} {request_id} (score {int(score)}): {note.strip()}")


def attach(con, request_id, by, kind, label, ref, time=None) -> None:
    """Add evidence to a request's record: a file, a link, test output, a branch. It is logged like any other move."""
    with _tx(con):
        if not con.execute("SELECT 1 FROM requests WHERE id=?", (request_id,)).fetchone():
            raise Refused(f"no request {request_id}")
        con.execute("INSERT INTO artifacts (request_id, time, by, kind, label, ref) VALUES (?,?,?,?,?,?)",
                    (request_id, time or now(), by, kind, label, ref))
        _log(con, request_id, by, "attach", {"kind": kind, "label": label, "ref": ref}, time)


def record_usage(con, request_id, by, tokens, model, note="") -> None:
    """Tokens a run used, as evidence on the request (standing() adds these up per member)."""
    attach(con, request_id, by, "usage", f"{int(tokens):,} tokens, {model}" + (f" ({note})" if note else ""), str(int(tokens)))


def org_event(con, actor, action, detail, time=None) -> None:
    """An organisation-level event (hire, rules change) in the same hash-chained log, under request id ORG."""
    with _tx(con):
        _log(con, ORG, actor, action, detail, time)


# ---------------------------------------------------------------- reading

def history(con, request_id) -> list[dict]:
    return [dict(e) for e in con.execute("SELECT * FROM events WHERE request_id=? ORDER BY seq", (request_id,))]


def record(con, request_id) -> dict:
    """Everything that belongs to one request: the request, its log, its evidence and its feedback."""
    r = con.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone()
    if r is None:
        raise Refused(f"no request {request_id}")
    return {"request": dict(r), "history": history(con, request_id),
            "artifacts": [dict(a) for a in con.execute("SELECT * FROM artifacts WHERE request_id=? ORDER BY id", (request_id,))],
            "feedback": [dict(f) for f in con.execute("SELECT * FROM feedback WHERE request_id=?", (request_id,))]}


def standing(con, members, rule_set) -> dict:
    """Per member: jobs done, in review, queued, current job, scores, tokens, and whether probation can end."""
    need = rule_set["probation"]
    out = {}
    for name in members:
        done = con.execute("SELECT COUNT(*) FROM requests WHERE assignee=? AND status='done'", (name,)).fetchone()[0]
        scores = [x[0] for x in con.execute("SELECT score FROM feedback WHERE member=?", (name,))]
        doing = con.execute("SELECT id FROM requests WHERE assignee=? AND status='doing'", (name,)).fetchone()
        queued = con.execute("SELECT COUNT(*) FROM requests WHERE assignee=? AND status IN ('classified','approved')",
                             (name,)).fetchone()[0]
        review = con.execute("SELECT COUNT(*) FROM requests WHERE assignee=? AND status='review'", (name,)).fetchone()[0]
        tokens = con.execute("SELECT COALESCE(SUM(CAST(ref AS INTEGER)), 0) FROM artifacts a JOIN requests r "
                             "ON r.id = a.request_id WHERE a.kind='usage' AND r.assignee=?", (name,)).fetchone()[0]
        avg = sum(scores) / len(scores) if scores else None
        out[name] = {"done": done, "review": review, "scores": len(scores), "average": avg,
                     "doing": doing["id"] if doing else None, "queued": queued, "tokens": tokens,
                     "can_leave_probation": len(scores) >= need["min_scored_jobs"] and (avg or 0) >= need["min_average"]}
    return out


def stalled(con, hours: float = 2.0, at=None) -> list[dict]:
    """Requests in ``doing`` whose log has been silent for ``hours``: claimed, but nobody is working on them."""
    at = _dt.datetime.fromisoformat(at or now())
    out = []
    for r in con.execute("SELECT r.id, r.assignee, MAX(e.time) AS last FROM requests r JOIN events e "
                         "ON e.request_id = r.id WHERE r.status='doing' GROUP BY r.id"):
        idle = (at - _dt.datetime.fromisoformat(r["last"])).total_seconds() / 3600
        if idle >= hours:
            out.append({"id": r["id"], "assignee": r["assignee"], "silent_hours": round(idle, 1)})
    return out


def today(con, day=None) -> dict:
    """What each member got done on ``day`` (YYYY-MM-DD, UTC), read from the log; nobody writes their own report.
    done = requests a person accepted, credited to the assignee; submitted, started and asked by the actor."""
    day = day or now()[:10]
    out: dict = {}
    keys = {"accept": "done", "submit": "submitted", "claim": "started", "create": "asked"}
    for e in con.execute("SELECT e.*, r.assignee, r.title FROM events e LEFT JOIN requests r ON r.id = e.request_id "
                         "WHERE e.time >= ? AND e.time < ? ORDER BY e.seq", (day, day + "T99")):
        if e["action"] in keys:
            who = e["assignee"] if e["action"] == "accept" else e["actor"]
            out.setdefault(who, {k: [] for k in keys.values()})[keys[e["action"]]].append(
                {"id": e["request_id"], "title": e["title"] or ""})
    return {"day": day, "members": out}


# ---------------------------------------------------------------- order of work (Smith's rule)

def wspt_score(r: dict, rule_set: dict) -> float:
    """Value per unit of work. value = 2^(priority - 1): each priority step doubles what waiting costs.
    size = the kind's typical size in rules.json (an estimate, in rough agent-hours). The priority is clamped to
    ``priority.range`` first, so a stray value cannot overflow the float or jump the queue."""
    sizes = rule_set["sizes"]
    return 2 ** (clamp_priority(r["priority"], rule_set) - 1) / sizes.get(r["kind"], sizes["default"])


def order_queue(requests: list[dict], rule_set: dict) -> list[dict]:
    """Smith's rule (weighted shortest processing time): on one worker, doing jobs in decreasing order of value/size
    minimises the total value-weighted completion time (W. E. Smith, 1956). Each agent is one worker and only does
    its own requests, so apply it per agent queue. Ties: oldest first."""
    return sorted(requests, key=lambda r: (-wspt_score(r, rule_set), r["created"], r["id"]))


def next_for(con, member, rule_set) -> dict | None:
    """The member's next approved request by Smith's rule. Reads only; claims nothing."""
    rows = [dict(r) for r in con.execute("SELECT * FROM requests WHERE assignee=? AND status='approved'", (member,))]
    ordered = order_queue(rows, rule_set)
    return ordered[0] if ordered else None


def backup(con, target) -> Path:
    """A consistent copy of the live database (SQLite backup API, safe while it is in use). Written to a temporary
    name and renamed, so the copy appears complete or not at all."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    dst = sqlite3.connect(str(tmp))
    try:
        con.backup(dst)
    finally:
        dst.close()
    tmp.replace(target)
    return target
