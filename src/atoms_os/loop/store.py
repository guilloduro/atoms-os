"""Where the loop keeps things, and the goal lifecycle.

Layout under a project folder (runtime data; keep ``.atoms/`` out of git unless you mean to publish it)::

    .atoms/ledger.sqlite            atoms_os.ledger: every goal transition, plan, run, release (hash-chained)
    .atoms/issues.json              the engine-issue register shared with atoms_os.experiments (read on every
                                    release and current-only query; absent means no issue filed)
    .atoms/loop/project.json        a copy of the declared human approvers (the ledger holds the declaration)
    .atoms/loop/goals/<name>.json   goal definitions as drafted (never overwritten)
    .atoms/loop/loop.sqlite         runs, method releases, releases, and the stage-result index used as the cache
                                    (append-only by trigger)

Goal lifecycle: ``draft -> approved -> running -> done | stopped`` (``stopped`` also from draft or approved).
Anyone, agent or human, may draft or stop. Only a declared human approver may approve, and the approval is for the
exact goal content (its sha256): a goal file changed after approval cannot run. Nothing runs before approval: the
state is replayed from the ledger, and an event that is not a valid transition (an approval by someone who is not a
declared approver, or of content other than the draft) does not count. ``done`` needs the limits of the conclusion.
A goal name is used once. Every transition, and every refused attempt, is a ledger event.

Approvers are declared once, before the first goal, as a ledger event; ``project.json`` is a copy, and a copy that
differs from the ledger is refused. Run records are anchored in the ledger: each run's ledger event carries the
sha256 of its record, and a record that no longer matches is reported by :meth:`LoopProject.run_problems`, never
released and never served from the cache.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .. import ledger
from .goal import Goal
from .stages import Refused

STATES = ("draft", "approved", "running", "done", "stopped")
ACTOR_TYPES = ("human", "agent")

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(seq INTEGER PRIMARY KEY AUTOINCREMENT, goal TEXT NOT NULL, run_no INTEGER NOT NULL,
  phase TEXT NOT NULL, fidelity TEXT NOT NULL, executed INTEGER NOT NULL, budget INTEGER NOT NULL,
  status TEXT NOT NULL, objective REAL, record TEXT NOT NULL, sha256 TEXT NOT NULL, time TEXT NOT NULL,
  UNIQUE(goal, run_no));
CREATE TABLE IF NOT EXISTS method_releases(seq INTEGER PRIMARY KEY AUTOINCREMENT, method TEXT NOT NULL,
  version TEXT NOT NULL, fingerprint TEXT NOT NULL, files TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL,
  time TEXT NOT NULL, UNIQUE(method, version));
CREATE TABLE IF NOT EXISTS releases(seq INTEGER PRIMARY KEY AUTOINCREMENT, artifact TEXT NOT NULL,
  version TEXT NOT NULL, goal TEXT NOT NULL, run_no INTEGER NOT NULL, design TEXT NOT NULL, changes TEXT NOT NULL,
  actor TEXT NOT NULL, reason TEXT NOT NULL, time TEXT NOT NULL, UNIQUE(artifact, version));
CREATE TABLE IF NOT EXISTS stage_results(key TEXT PRIMARY KEY, goal TEXT NOT NULL, run_no INTEGER NOT NULL,
  stage TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS runs_budget BEFORE INSERT ON runs WHEN NEW.executed = 1 AND
  (SELECT COUNT(*) FROM runs WHERE goal = NEW.goal AND executed = 1) >= NEW.budget
  BEGIN SELECT RAISE(ABORT, 'run budget exhausted'); END;
"""
APPEND_ONLY = ("runs", "method_releases", "releases", "stage_results")
TRANSITIONS = {None: ("draft",), "draft": ("approved", "stopped"), "approved": ("running", "stopped"),
               "running": ("done", "stopped")}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class LoopProject:
    """One project folder. ``LoopProject(root, approvers=[...])`` declares the human approvers the first time, as
    a ledger event, before any goal is drafted; later it reads them back from the ledger. Declaring a different set
    later is refused (approvers are not silently changed), and so is a ``project.json`` that differs from the
    ledger."""

    def __init__(self, root, approvers=None, ledger_db=None):
        self.root = Path(root)
        self.home = self.root / ".atoms" / "loop"
        self.home.mkdir(parents=True, exist_ok=True)
        self.ledger_db = Path(ledger_db) if ledger_db else self.root / ".atoms" / "ledger.sqlite"
        self.db = self.home / "loop.sqlite"
        self.issues_file = self.root / ".atoms" / "issues.json"
        cfg = self.home / "project.json"
        stored = sorted(json.loads(cfg.read_text(encoding="utf-8")).get("approvers", [])) if cfg.is_file() else None
        declared, any_goal = None, False
        for e in self.events():
            if e["subject"] == "loop/project" and e["action"] == "loop.approvers" and declared is None:
                declared = sorted(e["detail"]["approvers"])
            any_goal = any_goal or e["subject"].startswith("loop/goal/")
        wanted = sorted(set(approvers)) if approvers is not None else None
        if declared is not None:
            if stored is not None and stored != declared:
                raise Refused(f"project.json lists approvers {stored}, but the ledger declared {declared}; "
                              f"approvers are changed by declaring them, not by editing project.json")
            if wanted is not None and wanted != declared:
                raise Refused(f"approvers are already declared for this project ({declared}); they are not changed "
                              f"by opening it with a different list")
            self.approvers = declared
        else:
            if stored:
                raise Refused(f"project.json lists approvers {stored} that were never declared in the ledger")
            if wanted and (any_goal or self.goals()):
                raise Refused("approvers must be declared before the first goal is drafted; this project already "
                              "has goals")
            self.approvers = wanted or []
            if self.approvers:
                self.emit("loop", "loop.approvers", "loop/project", f"approvers declared: {self.approvers}",
                          detail={"approvers": self.approvers})
            if self.approvers or not cfg.is_file():
                with cfg.open("w", encoding="utf-8", newline="\n") as fh:
                    fh.write(json.dumps({"approvers": self.approvers}, indent=1) + "\n")
        con = self.connect()
        try:
            con.executescript(SCHEMA)
            for t in APPEND_ONLY:
                for verb in ("UPDATE", "DELETE"):
                    con.execute(f"CREATE TRIGGER IF NOT EXISTS {t}_no_{verb.lower()} BEFORE {verb} ON {t} "
                                f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END")
            con.commit()
        finally:
            con.close()

    # -- plumbing ----------------------------------------------------------------------------------------------
    def connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db, timeout=10)
        con.row_factory = sqlite3.Row
        return con

    def emit(self, actor, action, subject, summary, verdict=None, metrics=None, detail=None) -> int | None:
        return ledger.emit(actor, action, subject, summary, verdict=verdict, metrics=metrics, detail=detail,
                           db=self.ledger_db, root=self.root)

    def events(self, subject: str | None = None) -> list[dict]:
        evs = ledger.events(db=self.ledger_db)
        return [e for e in evs if subject is None or e["subject"] == subject]

    # -- goals ---------------------------------------------------------------------------------------------------
    def goal_path(self, name: str) -> Path:
        return self.home / "goals" / f"{name}.json"

    def goal(self, name: str) -> Goal:
        p = self.goal_path(name)
        if not p.is_file():
            raise Refused(f"no goal named {name}")
        return Goal.from_dict(json.loads(p.read_text(encoding="utf-8")))

    def goals(self) -> list[str]:
        return sorted(p.stem for p in (self.home / "goals").glob("*.json"))

    @staticmethod
    def _subject(name: str) -> str:
        return f"loop/goal/{name}"

    def history(self, name: str) -> list[dict]:
        return [e for e in self.events(self._subject(name)) if e["action"].startswith("loop.goal.")]

    def transitions(self, name: str) -> list[dict]:
        """The goal's valid transitions, replayed from the ledger. An event that is not a valid transition from
        the current state is ignored, and so is an approval by anyone but a declared human approver or of content
        other than the drafted goal."""
        state, drafted, out = None, None, []
        for e in self.history(name):
            if e["verdict"] == "REFUSED":
                continue
            to = e["action"].rsplit(".", 1)[1]
            if to not in TRANSITIONS.get(state, ()):
                continue
            detail = e.get("detail") or {}
            if to == "draft":
                drafted = detail.get("goal_sha256")
            if to == "approved" and (e["actor"] not in self.approvers or detail.get("actor_type") != "human"
                                     or not drafted or detail.get("goal_sha256") != drafted):
                continue
            state = to
            out.append(e)
        return out

    def state(self, name: str) -> str:
        valid = self.transitions(name)
        if not valid:
            raise Refused(f"no goal named {name}")
        return valid[-1]["action"].rsplit(".", 1)[1]

    def approved_digest(self, name: str) -> str | None:
        for e in self.transitions(name):
            if e["action"] == "loop.goal.approved":
                return e["detail"]["goal_sha256"]
        return None

    def _check_actor(self, actor: str, actor_type: str) -> None:
        if not actor or not str(actor).strip():
            raise Refused("an action needs a named actor")
        if actor_type not in ACTOR_TYPES:
            raise Refused(f"actor_type must be human or agent, not {actor_type!r}")

    def _refuse(self, name: str, action: str, actor: str, actor_type: str, why: str):
        self.emit(actor, f"loop.goal.{action}", self._subject(name), f"refused: {why}", verdict="REFUSED",
                  detail={"actor_type": actor_type})
        raise Refused(why)

    def _transition(self, name: str, to: str, actor: str, actor_type: str, summary: str, detail: dict | None = None):
        self.emit(actor, f"loop.goal.{to}", self._subject(name), summary, verdict="OK",
                  detail=dict(detail or {}, actor_type=actor_type))

    def draft(self, goal: Goal, actor: str, actor_type: str) -> str:
        """Anyone may draft. The definition file is written once; drafting a different goal under an existing name
        is refused (draft it under a new name)."""
        self._check_actor(actor, actor_type)
        p = self.goal_path(goal.name)
        if p.exists():
            raise Refused(f"goal {goal.name} already exists; a changed goal is a new goal with a new name")
        if self.history(goal.name):
            raise Refused(f"goal name {goal.name} was used before (its history is in the ledger); a new goal needs a "
                          f"new name")
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("x", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(goal.to_dict(), indent=1, sort_keys=True) + "\n")
        self._transition(goal.name, "draft", actor, actor_type, f"goal drafted: {goal.sense} {goal.objective}, "
                         f"{len(goal.constraints)} constraints, budget {goal.budget} runs",
                         {"goal_sha256": goal.digest(), "goal": goal.to_dict()})
        return goal.digest()

    def approve(self, name: str, actor: str, actor_type: str, reason: str = "") -> str:
        """Only a declared human approver, only from draft. Returns the approved goal sha256."""
        self._check_actor(actor, actor_type)
        st = self.state(name)
        if actor_type != "human":
            self._refuse(name, "approved", actor, actor_type,
                         f"{actor} is an agent: only a declared human approver can approve a goal")
        if actor not in self.approvers:
            self._refuse(name, "approved", actor, actor_type,
                         f"{actor} is not a declared approver of this project ({', '.join(self.approvers) or 'none'})")
        if st != "draft":
            self._refuse(name, "approved", actor, actor_type, f"goal {name} is {st}, only a draft can be approved")
        g = self.goal(name)
        self._transition(name, "approved", actor, actor_type, f"goal approved by {actor}" +
                         (f": {reason}" if reason else ""), {"goal_sha256": g.digest(), "reason": reason})
        return g.digest()

    def start(self, name: str, actor: str, actor_type: str, plan: dict) -> Goal:
        """approved -> running. Refused before approval, and when the goal file changed since its approval."""
        self._check_actor(actor, actor_type)
        st = self.state(name)
        if st != "approved":
            self._refuse(name, "running", actor, actor_type,
                         f"goal {name} is {st}: nothing runs before a human approves the goal" if st == "draft"
                         else f"goal {name} is {st}: it can start only once, from approved")
        g = self.goal(name)
        if g.digest() != self.approved_digest(name):
            self._refuse(name, "running", actor, actor_type,
                         f"goal {name} changed after it was approved; draft the change as a new goal")
        self._transition(name, "running", actor, actor_type, "plan written, runs start", {"plan": plan})
        return g

    def require_running(self, name: str) -> Goal:
        st = self.state(name)
        if st != "running":
            raise Refused(f"goal {name} is {st}: runs are allowed only while it is running")
        g = self.goal(name)
        if g.digest() != self.approved_digest(name):
            raise Refused(f"goal {name} changed after it was approved")
        return g

    def finish(self, name: str, actor: str, actor_type: str, limits: list[str], summary: str = "") -> None:
        """running -> done. ``limits``: what was idealised or not modelled, so nobody reads more into the result
        than it holds. Refused without them."""
        self._check_actor(actor, actor_type)
        st = self.state(name)
        lims = [str(x).strip() for x in (limits or []) if str(x).strip()]
        if st != "running":
            self._refuse(name, "done", actor, actor_type, f"goal {name} is {st}, only a running goal can be done")
        if not lims:
            self._refuse(name, "done", actor, actor_type,
                         "state the limits of the conclusion (what was idealised or not modelled) before done")
        self._transition(name, "done", actor, actor_type, summary or "goal done", {"limits": lims})

    def stop(self, name: str, actor: str, actor_type: str, reason: str) -> None:
        self._check_actor(actor, actor_type)
        st = self.state(name)
        if not reason or not reason.strip():
            self._refuse(name, "stopped", actor, actor_type, "stopping a goal needs a reason")
        if st in ("done", "stopped"):
            self._refuse(name, "stopped", actor, actor_type, f"goal {name} is already {st}")
        self._transition(name, "stopped", actor, actor_type, f"stopped: {reason}", {"reason": reason})

    def limits(self, name: str) -> list[str]:
        for e in self.transitions(name):
            if e["action"] == "loop.goal.done":
                return list(e["detail"]["limits"])
        return []

    def plan_of(self, name: str) -> dict | None:
        for e in self.transitions(name):
            if e["action"] == "loop.goal.running":
                return e["detail"]["plan"]
        return None

    # -- cache ---------------------------------------------------------------------------------------------------
    @staticmethod
    def cache_key(stage_name: str, method: str, fingerprint: str, inputs: dict, outputs: dict | None = None) -> str:
        """Key of one stage result: stage, method, fingerprint, resolved inputs and the declared outputs with units
        (a stage that declares one more output does not reuse a result without it)."""
        return sha256_text(canonical({"stage": stage_name, "method": method, "fingerprint": fingerprint,
                                      "inputs": inputs, "outputs": outputs}))

    def run_anchors(self) -> dict[tuple[str, int], str]:
        """``{(goal, run_no): record sha256}`` from the first ``loop.run`` ledger event of each run."""
        out: dict[tuple[str, int], str] = {}
        for e in ledger.events(db=self.ledger_db):
            if e["action"] == "loop.run" and e["subject"].startswith("loop/goal/"):
                d = e.get("detail") or {}
                out.setdefault((e["subject"][len("loop/goal/"):], d.get("run_no")), d.get("record_sha256"))
        return out

    def cache_get(self, key: str, anchors: dict | None = None) -> dict | None:
        """The outputs of an earlier stage result with this key, read from the run record that computed it. A
        record that no longer matches its ledger anchor is not served."""
        con = self.connect()
        try:
            row = con.execute("SELECT goal, run_no, stage FROM stage_results WHERE key=?", (key,)).fetchone()
            if row is None:
                return None
            rec = con.execute("SELECT record, sha256 FROM runs WHERE goal=? AND run_no=?",
                              (row["goal"], row["run_no"])).fetchone()
        finally:
            con.close()
        if rec is None or sha256_text(rec["record"]) != rec["sha256"]:
            return None
        anchors = self.run_anchors() if anchors is None else anchors
        if anchors.get((row["goal"], row["run_no"])) != rec["sha256"]:
            return None
        st = json.loads(rec["record"]).get("stages", {}).get(row["stage"], {})
        if st.get("cache_key") != key or st.get("cache_hit") or "outputs" not in st:
            return None
        return dict(st["outputs"])

    # -- runs ----------------------------------------------------------------------------------------------------
    def executed_count(self, goal: str) -> int:
        con = self.connect()
        try:
            return con.execute("SELECT COUNT(*) FROM runs WHERE goal=? AND executed=1", (goal,)).fetchone()[0]
        finally:
            con.close()

    def add_run(self, goal: Goal, record: dict, actor: str) -> dict:
        """Append one run record (and a ledger event carrying its sha256). Refused unless the goal is running and
        ``goal`` is the approved goal; the database refuses an executed run past the approved budget. Stage
        results computed in this run (not cache hits) become available to the cache."""
        approved = self.require_running(goal.name)
        if goal.digest() != approved.digest():
            raise Refused(f"the goal given for {goal.name} is not the approved goal (sha256 "
                          f"{approved.digest()[:12]}); runs are recorded against the approved goal only")
        con = self.connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            n = con.execute("SELECT COALESCE(MAX(run_no), 0) FROM runs WHERE goal=?", (goal.name,)).fetchone()[0] + 1
            record = dict(record, goal=goal.name, run_no=n, time=now())
            sha = sha256_text(canonical(record))
            con.execute("INSERT INTO runs(goal, run_no, phase, fidelity, executed, budget, status, objective, record, "
                        "sha256, time) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (goal.name, n, record["phase"], record["fidelity"], int(record["executed"]), approved.budget,
                         record["status"], record.get("objective"), canonical(record), sha, record["time"]))
            for stage, st in (record.get("stages") or {}).items():
                if st.get("cache_key") and not st.get("cache_hit") and "outputs" in st:
                    con.execute("INSERT OR IGNORE INTO stage_results(key, goal, run_no, stage) VALUES (?,?,?,?)",
                                (st["cache_key"], goal.name, n, stage))
            con.execute("COMMIT")
        except sqlite3.IntegrityError as e:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise Refused(str(e)) from None
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()
        design = ", ".join(f"{k}={v:g}" for k, v in record["design"].items())
        self.emit(actor, "loop.run", self._subject(goal.name),
                  f"run {n} ({record['phase']}): {design} -> {record['status']}"
                  + (f" ({record['reason']})" if record.get("reason") else ""),
                  verdict=record["status"].upper(),
                  metrics={"objective": record["objective"]} if record.get("objective") is not None else None,
                  detail={"run_no": n, "record_sha256": sha, "executed": record["executed"]})
        return dict(record, sha256=sha)

    def runs(self, goal: str | None = None) -> list[dict]:
        con = self.connect()
        try:
            q = "SELECT record, sha256 FROM runs" + (" WHERE goal=?" if goal else "") + " ORDER BY seq"
            rows = con.execute(q, (goal,) if goal else ()).fetchall()
        finally:
            con.close()
        return [dict(json.loads(r["record"]), sha256=r["sha256"]) for r in rows]

    def run(self, goal: str, run_no: int) -> dict:
        for r in self.runs(goal):
            if r["run_no"] == int(run_no):
                return r
        raise Refused(f"goal {goal} has no run {run_no}")

    def run_problems(self, goal: str, anchors: dict | None = None) -> dict[int, str]:
        """``{run_no: problem}`` for run records that no longer match their own sha256 or the sha256 the ledger
        recorded when the run was added (an edited table, a dropped trigger, a forged row)."""
        anchors = self.run_anchors() if anchors is None else anchors
        con = self.connect()
        try:
            rows = con.execute("SELECT run_no, record, sha256 FROM runs WHERE goal=? ORDER BY seq", (goal,)).fetchall()
        finally:
            con.close()
        out = {}
        for r in rows:
            sha = sha256_text(r["record"])
            if sha != r["sha256"]:
                out[r["run_no"]] = f"run {goal}#{r['run_no']}: the record does not match its stored sha256"
            elif anchors.get((goal, r["run_no"])) != sha:
                out[r["run_no"]] = (f"run {goal}#{r['run_no']}: the record does not match the ledger (sha256 "
                                    f"{sha[:12]} vs {str(anchors.get((goal, r['run_no'])))[:12]}); it was edited")
        return out
