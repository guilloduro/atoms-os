"""Acceptance tests for atoms_os.agents: roster, routing, the request queue, the approval gate, the hash-chained log,
the work order and staff numbers. Every test uses its own temporary database and a copy of the example roster."""
import itertools
import json
import random
import shutil
import sqlite3
import threading
from pathlib import Path

import pytest

from atoms_os import agents, ledger
from atoms_os.agents import cli, staff_id, workqueue

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "agents"
KEY = b"test key, not a real key"
HUMAN, REQ, TEST, REV = "founder", "requirements-engineer", "test-engineer", "reviewer"


@pytest.fixture
def env(tmp_path):
    shutil.copytree(EXAMPLE / "roster", tmp_path / "roster")
    con = agents.connect(tmp_path / "agents.sqlite")
    yield tmp_path, con, agents.roster(tmp_path / "roster"), agents.load_rules(EXAMPLE / "rules.json")
    con.close()


def refused(fn, *a, **k):
    with pytest.raises(agents.Refused) as e:
        fn(*a, **k)
    return str(e.value)


# ---------------------------------------------------------------- roster

def test_example_roster_is_valid(env):
    _, _, m, r = env
    assert agents.check_roster(m, {d["id"] for d in r["departments"]}, r["models"]) == []
    assert m[HUMAN]["kind"] == "human" and m[HUMAN]["reports_to"] == "none"
    assert all(mm["status"] == "probation" for mm in m.values() if mm["kind"] == "agent")
    ids = [mm["id"] for mm in m.values()]
    assert len(set(ids)) == len(ids) and all(staff_id.damm_valid(i) for i in ids)


def test_roster_check_catches_loops_unknown_bosses_duplicate_ids_and_bad_models(env):
    _, _, m, r = env
    def broken(change):
        b = {k: dict(v) for k, v in m.items()}
        change(b)
        return agents.check_roster(b, {d["id"] for d in r["departments"]}, r["models"])
    assert any("loop" in p for p in broken(lambda b: (b[REQ].update(reports_to=REV), b[REV].update(reports_to=REQ))))
    assert any("unknown member" in p for p in broken(lambda b: b[TEST].update(reports_to="nobody")))
    assert any("also used" in p for p in broken(lambda b: b[TEST].update(id=b[REV]["id"])))
    assert any("check digit" in p for p in broken(lambda b: b[TEST].update(id="12345678")))
    assert any("not a person" in p for p in broken(lambda b: b[HUMAN].update(kind="agent", model="large", effort="low")))
    assert any("needs a model" in p for p in broken(lambda b: b[TEST].update(model="unlisted")))
    assert any("unknown department" in p for p in broken(lambda b: b[TEST].update(department="sales")))


def test_hiring_writes_a_file_with_a_fresh_id_on_probation_and_memory(env):
    d, _, _, r = env
    mid = agents.hire(d / "roster", "analysis-engineer", "analysis engineer", "engineering", REV,
                      "an example new role", ["claim"], key=KEY, model="large", effort="medium")
    agents.remember(d / "roster", "analysis-engineer", "2026-01-02 RQ-0001 (score 5): example lesson")
    m = agents.roster(d / "roster")
    assert m["analysis-engineer"]["id"] == mid and m["analysis-engineer"]["status"] == "probation"
    assert m["analysis-engineer"]["seq"] == "4" and "example lesson" in m["analysis-engineer"]["memory"]
    assert agents.check_roster(m, {x["id"] for x in r["departments"]}, r["models"]) == []
    assert "already on the roster" in refused(agents.hire, d / "roster", "analysis-engineer", "x", "engineering", REV,
                                              "x", [], key=KEY)
    assert "not on the roster" in refused(agents.hire, d / "roster", "other", "x", "engineering", "nobody", "x", [], key=KEY)


# ---------------------------------------------------------------- routing

def test_routing_is_deterministic_and_stamps_the_rules_version(env):
    _, _, _, r = env
    a = agents.classify("Build a test script\nimplement the logger", "human", r)
    assert a == agents.classify("Build a test script\nimplement the logger", "human", r)
    assert a["kind"] == "build" and a["assignee"] == TEST and a["model"] == "large" and a["rules_version"] == 1
    assert a["priority"] == 4  # kind priority 3 + 1 because a person asked
    assert agents.classify("Build a test script", "agent", r)["priority"] == 3
    assert agents.classify("Build a test script, urgent", "agent", r)["priority"] == 4
    assert agents.classify("Build a test script someday", "agent", r)["priority"] == 2
    p = agents.classify("review: implement and test everything", "agent", r)  # the prefix decides, not the keywords
    assert p["kind"] == "review" and p["prefix"] == "review:"
    t = agents.classify("lunch order", "human", r)
    assert t["kind"] == "triage" and t["assignee"] == agents.routing.dispatcher(r) == REV
    for text in ("urgent asap blocking build", "someday maybe review"):  # clamped to 1..5
        assert 1 <= agents.classify(text, "human", r)["priority"] <= 5


def test_routing_eval_scores_the_rules_on_labelled_cases(env):
    _, _, _, r = env
    cases = json.loads((EXAMPLE / "routing_cases.json").read_text(encoding="utf-8"))["cases"]
    res = agents.evaluate_routing(cases, r)
    assert res["cases"] == len([c for c in cases if c["expected_kind"] != "triage"]) and res["rules_version"] == 1
    assert res["correct"] == sum(x["got"] == x["expected"] for x in res["rows"])
    always_build = agents.evaluate_routing(cases, r, router=lambda c, rs: "build")
    assert always_build["correct"] == sum(c["expected_kind"] == "build" for c in cases)


# ---------------------------------------------------------------- the queue and its rules

def test_life_of_a_request_and_its_rules(env):
    d, con, m, r = env
    rid = agents.add_request(con, TEST, "Need a datasheet source", "find the source for the yield strength", "test", m, r)
    row = con.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
    assert row["status"] == "classified" and row["assignee"] == REQ and row["priority"] == 3  # an agent asked: no bonus
    classify_event = agents.history(con, rid)[1]
    assert classify_event["actor"] == "rules.json v1" and json.loads(classify_event["detail"])["rules_version"] == 1
    assert "only founder approves" in refused(agents.act, con, rid, "approve", REV, m, r)
    assert "not possible while" in refused(agents.act, con, rid, "claim", REQ, m, r)
    agents.act(con, rid, "approve", HUMAN, m, r)
    agents.act(con, rid, "claim", REQ, m, r)
    agents.act(con, rid, "submit", REQ, m, r, result="source found, page cited")
    assert "feedback is given on finished" in refused(agents.feedback, con, rid, HUMAN, 5, "early", m)
    assert "may not accept" in refused(agents.act, con, rid, "accept", REV, m, r)
    agents.act(con, rid, "accept", HUMAN, m, r)
    assert "feedback comes from a person" in refused(agents.feedback, con, rid, REV, 5, "great", m)
    agents.feedback(con, rid, HUMAN, 4, "clear and cited", m, roster_path=d / "roster")
    assert "clear and cited" in agents.roster(d / "roster")[REQ]["memory"]
    st = agents.standing(con, m, r)[REQ]
    assert st["done"] == 1 and st["average"] == 4 and not st["can_leave_probation"]
    assert [e["action"] for e in agents.history(con, rid)] == ["create", "classify", "approve", "claim", "submit",
                                                              "accept", "feedback"]
    assert "unknown action" in refused(agents.act, con, rid, "teleport", HUMAN, m, r)
    assert "no request" in refused(agents.act, con, "RQ-9999", "comment", HUMAN, m, r, note="x")
    assert "not on the roster" in refused(agents.act, con, rid, "comment", "stranger", m, r)
    assert "needs a title" in refused(agents.add_request, con, HUMAN, " ", "text", "test", m, r)


def test_every_request_waits_for_a_logged_human_approval(env):
    d, con, m, r = env
    assert r["approval"]["auto_approve"] is False
    made = [agents.add_request(con, HUMAN, "Build it now, urgent asap", "implement the rig script", "test", m, r),
            agents.add_request(con, TEST, "Review the plan", "check the plan", "test", m, r),
            agents.add_request(con, REV, "anything", "nothing the rules know", "test", m, r)]
    assert {x["status"] for x in con.execute("SELECT status FROM requests")} == {"classified"}
    # a status forced to approved behind the queue's back still cannot be claimed: the gate reads the log
    con.execute("UPDATE requests SET status='approved' WHERE id=?", (made[1],))
    con.commit()
    assert "no logged approval" in refused(agents.act, con, made[1], "claim", REV, m, r)
    con.execute("UPDATE requests SET status='classified' WHERE id=?", (made[1],))
    con.commit()
    # an agent cannot approve, nor can a person who is not a listed approver, even with the permission
    assert "only founder approves" in refused(agents.act, con, made[1], "approve", REV, m, r)
    agents.hire(d / "roster", "visitor", "visitor", "leadership", HUMAN, "a second person", ["approve"], key=KEY,
                kind="human")
    m2 = agents.roster(d / "roster")
    assert "only founder approves" in refused(agents.act, con, made[1], "approve", "visitor", m2, r)
    agents.act(con, made[1], "approve", HUMAN, m2, r)
    agents.act(con, made[1], "claim", REV, m2, r)
    for row in con.execute("SELECT id FROM requests WHERE status IN ('approved','doing','review','done')").fetchall():
        assert [e["actor"] for e in agents.history(con, row["id"]) if e["action"] == "approve"] == [HUMAN]


def test_reject_rework_and_release_need_a_reason(env):
    _, con, m, r = env
    rid = agents.add_request(con, HUMAN, "Review the load case", "check the numbers", "test", m, r)
    agents.act(con, rid, "approve", HUMAN, m, r)
    agents.act(con, rid, "claim", REV, m, r)
    assert "needs a reason" in refused(agents.act, con, rid, "release", HUMAN, m, r)
    assert "may not release" in refused(agents.act, con, rid, "release", REV, m, r, note="not on it")
    assert agents.act(con, rid, "release", HUMAN, m, r, note="silent for a week") == "approved"
    agents.act(con, rid, "claim", REV, m, r)
    agents.act(con, rid, "submit", REV, m, r, result="checked")
    assert "needs a reason" in refused(agents.act, con, rid, "rework", HUMAN, m, r)
    assert agents.act(con, rid, "rework", HUMAN, m, r, note="add the units") == "doing"
    agents.act(con, rid, "submit", REV, m, r, result="checked, units added")
    assert "needs a reason" in refused(agents.act, con, rid, "reject", HUMAN, m, r, note="  ")
    assert agents.act(con, rid, "reject", HUMAN, m, r, note="duplicate of another request") == "rejected"
    assert agents.act(con, rid, "comment", TEST, m, r, note="noted") == "rejected"  # comments are always allowed


def test_reassign_changes_only_listed_fields_and_checks_the_assignee(env):
    _, con, m, r = env
    rid = agents.add_request(con, HUMAN, "Review the drawing", "check it", "test", m, r)
    agents.act(con, rid, "reassign", HUMAN, m, r, assignee=TEST, priority=5, note="ignored field")
    row = con.execute("SELECT assignee, priority FROM requests WHERE id=?", (rid,)).fetchone()
    assert (row["assignee"], row["priority"]) == (TEST, 5)
    assert "not on the roster" in refused(agents.act, con, rid, "reassign", HUMAN, m, r, assignee="nobody")


def test_log_is_append_only_and_tamper_evident(env):
    _, con, m, r = env
    rid = agents.add_request(con, HUMAN, "A", "first request", "test", m, r)
    agents.act(con, rid, "comment", REV, m, r, note="hello")
    assert agents.verify_log(con) == (True, 3)
    for sql in ("UPDATE events SET actor='x' WHERE seq=1", "DELETE FROM events WHERE seq=1"):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            con.execute(sql)
    con.execute("DROP TRIGGER events_no_update")  # someone bypasses the database rule ...
    con.execute("UPDATE events SET detail='{}' WHERE seq=2")
    con.commit()
    assert agents.verify_log(con, full=True) == (False, 1)  # ... and the full check says where: 1 valid event, then broken
    # The quick check starts at the last verified head and does not re-read older events: an edit below the
    # checkpoint is the full check's job, and an anchored head is the outside witness.
    assert agents.verify_log(con) == (True, 3)
    con.execute("UPDATE events SET hash='0' WHERE seq=3")  # rewriting the checkpointed head itself is caught,
    con.commit()
    assert agents.verify_log(con) == (False, 1)  # and the fallback full check then finds the earlier edit too


def test_anchor_head_writes_the_verified_head_into_the_ledger(env):
    d, con, m, r = env
    agents.add_request(con, HUMAN, "A", "first", "test", m, r)
    lg = d / "ledger.sqlite"
    seq = agents.anchor_head(con, ledger_db=lg)
    assert seq == 1 and agents.anchor_head(con, ledger_db=lg) is None  # same head: idempotent
    e = ledger.events(db=lg)[0]
    assert e["detail"] == {"head": workqueue.head(con), "events": 2} and ledger.verify(lg) == (True, 1)
    con.execute("DROP TRIGGER events_no_update")
    con.execute("UPDATE events SET actor='x' WHERE seq=1")
    con.commit()
    assert "broken" in refused(agents.anchor_head, con, ledger_db=lg)


class Interleave:
    """A connection wrapper: just before its first UPDATE, a second worker acts on its own connection. This forces the
    worst timing for two workers: both have read, neither has written."""
    def __init__(self, con, other):
        self.con, self.other, self.fired = con, other, False

    def execute(self, sql, *args):
        if not self.fired and sql.lstrip().upper().startswith("UPDATE"):
            self.fired = True
            self.other()
        return self.con.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self.con, name)


def test_concurrent_writes_serialize(env):
    d, con, m, r = env
    a = agents.add_request(con, HUMAN, "Research one", "research the docs", "test", m, r)
    b = agents.add_request(con, HUMAN, "Research two", "research the papers", "test", m, r)
    for rid in (a, b):
        agents.act(con, rid, "approve", HUMAN, m, r)
    con2 = agents.connect(d / "agents.sqlite", timeout=0.2)
    outcome = []

    def second_worker():
        try:
            agents.act(con2, b, "claim", REQ, m, r)
            outcome.append("claimed")
        except (agents.Refused, sqlite3.OperationalError) as e:
            outcome.append("stopped: " + str(e))

    agents.act(Interleave(con, second_worker), a, "claim", REQ, m, r)
    assert outcome and outcome[0].startswith("stopped"), outcome  # it waited for the lock and gave up
    claims = [e for e in agents.history(con, a) + agents.history(con, b) if e["action"] == "claim"]
    assert len(claims) == 1 and agents.verify_log(con, full=True)[0]
    agents.act(con2, b, "claim", REQ, m, r)  # once the lock is free it goes through
    assert con.execute("SELECT COUNT(*) FROM requests WHERE status='doing'").fetchone()[0] == 2
    con2.close()


def test_many_threads_claiming_one_request_exactly_one_wins(env):
    d, con, m, r = env
    rid = agents.add_request(con, HUMAN, "Build the rig script", "implement it", "test", m, r)
    agents.act(con, rid, "approve", HUMAN, m, r)
    results, barrier = [], threading.Barrier(6)

    def worker(name):
        c = agents.connect(d / "agents.sqlite", timeout=10)
        barrier.wait()
        try:
            agents.act(c, rid, "claim", name, m, r)
            results.append("won")
        except agents.Refused:
            results.append("refused")
        finally:
            c.close()

    threads = [threading.Thread(target=worker, args=(n,)) for n in (TEST, REQ, REV, TEST, REQ, REV)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["refused"] * 5 + ["won"]
    assert sum(e["action"] == "claim" for e in agents.history(con, rid)) == 1 and agents.verify_log(con, full=True)[0]


def test_stalled_today_next_and_record(env):
    d, con, m, r = env
    t0 = "2026-01-01T08:00:00+00:00"
    rid = agents.add_request(con, HUMAN, "Research one", "research the docs", "test", m, r, time=t0)
    agents.act(con, rid, "approve", HUMAN, m, r, time=t0)
    agents.act(con, rid, "claim", REQ, m, r, time=t0)
    assert agents.stalled(con, hours=2, at="2026-01-01T09:00:00+00:00") == []
    assert agents.stalled(con, hours=2, at="2026-01-01T11:00:00+00:00")[0]["id"] == rid
    day = agents.today(con, "2026-01-01")["members"]
    assert day[HUMAN]["asked"][0]["id"] == rid and day[REQ]["started"][0]["id"] == rid
    agents.attach(con, rid, REQ, "link", "source", "https://example.org/datasheet")
    workqueue.record_usage(con, rid, REQ, 1234, "large")
    rec = agents.record(con, rid)
    assert [a["kind"] for a in rec["artifacts"]] == ["link", "usage"]
    assert agents.standing(con, m, r)[REQ]["tokens"] == 1234
    # next_for follows Smith's rule: a small review outranks a big build at the same priority
    big = agents.add_request(con, HUMAN, "Build the rig", "implement the rig", "test", m, r)
    small = agents.add_request(con, HUMAN, "Review the drawing", "check the drawing", "test", m, r)
    for x in (big, small):
        agents.act(con, x, "reassign", HUMAN, m, r, assignee=TEST)
        agents.act(con, x, "approve", HUMAN, m, r)
    assert agents.next_for(con, TEST, r)["id"] == small
    assert agents.next_for(con, "nobody", r) is None
    copy = workqueue.backup(con, d / "backups" / "copy.sqlite")
    with sqlite3.connect(copy) as c2:
        assert c2.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 3


# ---------------------------------------------------------------- work order

def test_queue_order_is_optimal_by_brute_force(env):
    """Smith's rule claims value/size order minimises total value-weighted completion time on one worker. Check the
    claim against every possible order of small random job sets."""
    _, _, _, r = env
    kinds = [k for k in r["sizes"] if k != "default"]
    rnd = random.Random(1956)
    sizes = r["sizes"]

    def cost(order):
        return sum(2 ** (j["priority"] - 1) * sum(sizes[k["kind"]] for k in order[:i + 1]) for i, j in enumerate(order))

    for _ in range(200):
        jobs = [{"id": f"RQ-{i}", "created": f"2026-01-0{i}", "priority": rnd.randint(1, 5), "kind": rnd.choice(kinds)}
                for i in range(1, 7)]
        best = min(cost(list(p)) for p in itertools.permutations(jobs))
        assert abs(cost(agents.order_queue(jobs, r)) - best) < 1e-9


# ---------------------------------------------------------------- staff numbers

def test_damm_table_is_a_weakly_totally_antisymmetric_quasigroup():
    T, digits = staff_id.DAMM, range(10)
    assert all(sorted(T[i]) == list(digits) and sorted(T[x][i] for x in digits) == list(digits) for i in digits)
    assert all(T[i][i] == 0 for i in digits)
    assert all(x == y for c in digits for x in digits for y in digits if T[T[c][x]][y] == T[T[c][y]][x])
    assert staff_id.damm("572") == 4  # the published worked example
    for n in range(10 ** 4):  # every 4-digit body: every single-digit error and adjacent swap is caught
        body = f"{n:04d}"
        code = body + str(staff_id.damm(body))
        assert staff_id.damm_valid(code)
        for i in range(5):
            for dg in "0123456789":
                if dg != code[i]:
                    assert not staff_id.damm_valid(code[:i] + dg + code[i + 1:])
            if i < 4 and code[i] != code[i + 1]:
                assert not staff_id.damm_valid(code[:i] + code[i + 1] + code[i] + code[i + 2:])


def test_feistel_with_cycle_walking_is_a_bijection():
    key = b"any key at all"
    small = 50_000  # exhaustive on a small domain with a 16-bit network: every number is hit exactly once
    assert sorted(staff_id.permute(n, key, domain=small, half_bits=8) for n in range(small)) == list(range(small))
    first = [staff_id.staff_number(n, key) for n in range(5_000)]
    assert len(set(first)) == len(first) and all(len(x) == 8 and staff_id.damm_valid(x) for x in first)
    with pytest.raises(ValueError):
        staff_id.permute(-1, key)
    assert staff_id.pretty("48291735") == "4829-1735"


def test_staff_key_from_env_or_file(tmp_path, monkeypatch):
    monkeypatch.setenv(staff_id.ENV_KEY, "demo key")
    assert staff_id.key_from_env(tmp_path / "id_key") == b"demo key" and not (tmp_path / "id_key").exists()
    monkeypatch.delenv(staff_id.ENV_KEY)
    k = staff_id.key_from_env(tmp_path / "id_key")
    assert len(k) == 32 and staff_id.key_from_env(tmp_path / "id_key") == k


# ---------------------------------------------------------------- command line

def test_cli_add_act_list_show_verify_and_refusals(env, capsys):
    d, con, _, _ = env
    base = ["--db", str(d / "agents.sqlite"), "--roster", str(d / "roster"), "--rules", str(EXAMPLE / "rules.json")]
    assert cli.main(base + ["add", HUMAN, "Review the plan", "check the plan"]) == 0
    rid = capsys.readouterr().out.strip()
    assert rid == "RQ-0001"
    assert cli.main(base + ["act", rid, "claim", REV]) == 1
    assert "REFUSED" in capsys.readouterr().out
    assert cli.main(base + ["act", rid, "approve", HUMAN]) == 0
    assert cli.main(base + ["act", rid, "comment", REV, "note=starting soon"]) == 0
    assert cli.main(base + ["next", REV]) == 0 and rid in capsys.readouterr().out
    assert cli.main(base + ["list"]) == 0 and "approved" in capsys.readouterr().out
    assert cli.main(base + ["show", rid]) == 0 and "starting soon" in capsys.readouterr().out
    assert cli.main(base + ["roster"]) == 0 and "roster OK" in capsys.readouterr().out
    assert cli.main(base + ["verify"]) == 0 and "OK" in capsys.readouterr().out
    assert cli.main(base + ["eval", str(EXAMPLE / "routing_cases.json")]) == 0 and "correct" in capsys.readouterr().out


# ---------------------------------------------------------------- review regressions: who may move a request

def with_can(m, **grants):
    """A copy of the roster with some members' permissions (and optionally status) replaced."""
    out = {k: dict(v) for k, v in m.items()}
    for name, can in grants.items():
        name = name.replace("_", "-")
        if isinstance(can, tuple):
            can, status = can
            out[name]["status"] = status
        out[name]["can"] = list(can)
    return out


def approved_build(con, m, r):
    rid = agents.add_request(con, HUMAN, "build: the rig script", "implement it", "test", m, r)
    agents.act(con, rid, "approve", HUMAN, m, r)
    return rid  # routed to test-engineer


def test_reassign_needs_the_permission_and_values_from_the_rules(env):
    _, con, m, r = env
    rid = approved_build(con, m, r)
    # the reviewer's probe: an agent holding only 'comment' rewrote priority, model and assignee of an approved request
    assert "may not reassign" in refused(agents.act, con, rid, "reassign", REQ, m, r, priority=99, model="huge",
                                         assignee=REQ)
    for bad, needle in (({"priority": 99}, "priority"), ({"priority": 0}, "priority"), ({"priority": "high"}, "priority"),
                        ({"priority": True}, "priority"), ({"model": "huge"}, "model"), ({"effort": "extreme"}, "effort"),
                        ({"kind": "lunch"}, "kind"), ({"assignee": "nobody"}, "not on the roster"),
                        ({"note": "nothing to change"}, "changes nothing")):
        assert needle in refused(agents.act, con, rid, "reassign", HUMAN, m, r, **bad), bad
    row = con.execute("SELECT assignee, model, effort, priority FROM requests WHERE id=?", (rid,)).fetchone()
    assert dict(row) == {"assignee": TEST, "model": "large", "effort": "high", "priority": 4}  # nothing changed
    agents.act(con, rid, "reassign", HUMAN, m, r, priority="5", model="small", effort="low")  # CLI passes strings
    row = con.execute("SELECT model, effort, priority FROM requests WHERE id=?", (rid,)).fetchone()
    assert (row["model"], row["effort"], row["priority"]) == ("small", "low", 5)
    # an agent on probation may not reassign even with the permission; once out of probation it may
    on_probation = with_can(m, reviewer=(["reassign", "claim"], "probation"))
    assert "probation" in refused(agents.act, con, rid, "reassign", REV, on_probation, r, priority=3)
    active = with_can(m, reviewer=(["reassign", "claim"], "active"))
    agents.act(con, rid, "reassign", REV, active, r, priority=3)


def test_claim_needs_the_permission_and_the_routing_or_an_explicit_grant(env):
    _, con, m, r = env
    rid = approved_build(con, m, r)
    # the reviewer's probe: another agent, on probation and without a claim permission, took the request
    assert "may not claim" in refused(agents.act, con, rid, "claim", REV, with_can(m, reviewer=["classify"]), r)
    # the routed assignee also needs the permission
    assert "may not claim" in refused(agents.act, con, rid, "claim", TEST, with_can(m, test_engineer=[]), r)
    # holding 'claim' lets a member take only what the rules routed to it
    assert "routed to test-engineer" in refused(agents.act, con, rid, "claim", REV, m, r)
    # an explicit grant is ignored on probation, honoured after it
    assert "probation" in refused(agents.act, con, rid, "claim", REV, with_can(m, reviewer=(["claim:build"], "probation")), r)
    assert "may not claim" in refused(agents.act, con, rid, "claim", REV, with_can(m, reviewer=(["claim:review"], "active")), r)
    assert agents.act(con, rid, "claim", REV, with_can(m, reviewer=(["claim:build"], "active")), r) == "doing"
    assert con.execute("SELECT assignee FROM requests WHERE id=?", (rid,)).fetchone()[0] == REV
    other = approved_build(con, m, r)
    assert agents.act(con, other, "claim", REQ, with_can(m, requirements_engineer=(["claim:*"], "active")), r) == "doing"


def test_only_the_current_assignee_submits(env):
    _, con, m, r = env
    rid = approved_build(con, m, r)
    agents.act(con, rid, "claim", TEST, m, r)
    # the reviewer's probe: a third agent submitted a result for someone else's claim
    assert "only test-engineer" in refused(agents.act, con, rid, "submit", REV, m, r, result="done by someone else")
    assert "only test-engineer" in refused(agents.act, con, rid, "submit", HUMAN, m, r, result="x")
    assert agents.act(con, rid, "submit", TEST, m, r, result="script attached") == "review"


def test_no_agent_accepts_its_own_work_even_with_the_approve_permission(env):
    d, con, m, r = env
    rid = approved_build(con, m, r)
    rogue = with_can(m, test_engineer=(["claim", "approve"], "active"))
    agents.act(con, rid, "claim", TEST, rogue, r)
    agents.act(con, rid, "submit", TEST, rogue, r, result="trust me")
    for action in ("accept", "reject", "rework"):
        assert "listed human approver" in refused(agents.act, con, rid, action, TEST, rogue, r, note="x"), action
    agents.hire(d / "roster", "visitor", "visitor", "leadership", HUMAN, "a second person", ["approve"], key=KEY,
                kind="human")
    m2 = agents.roster(d / "roster")  # a person with the permission but not in approval.approvers
    assert "listed human approver" in refused(agents.act, con, rid, "accept", "visitor", m2, r)
    assert agents.act(con, rid, "rework", HUMAN, m, r, note="add the units") == "doing"
    assert "listed human approver" in refused(agents.act, con, rid, "release", TEST, rogue, r, note="x")
    assert agents.act(con, rid, "release", HUMAN, m, r, note="nobody on it") == "approved"


def test_work_order_score_is_bounded(env):
    _, _, _, r = env
    top = agents.wspt_score({"priority": 5, "kind": "build"}, r)
    # a priority outside the rules' range used to overflow (2 ** 999999 does not fit a float)
    assert agents.wspt_score({"priority": 10 ** 6, "kind": "build"}, r) == top
    assert agents.wspt_score({"priority": -40, "kind": "build"}, r) == agents.wspt_score({"priority": 1, "kind": "build"}, r)
    assert agents.order_queue([{"id": "A", "created": "1", "priority": 10 ** 6, "kind": "build"}], r)


# ---------------------------------------------------------------- review regressions: hiring

def test_hire_refuses_collisions_unknown_permissions_and_bad_fields(env):
    d, _, _, r = env
    before = (d / "roster" / "test-engineer.md").read_bytes()
    # 'Test Engineer' writes test-engineer.md: it used to overwrite another member's file
    assert "already" in refused(agents.hire, d / "roster", "Test Engineer", "x", "engineering", HUMAN, "a new role",
                                ["claim"], key=KEY, rules=r)
    assert (d / "roster" / "test-engineer.md").read_bytes() == before
    assert "unknown permission" in refused(agents.hire, d / "roster", "a1", "x", "engineering", HUMAN, "a new role",
                                           ["teleport"], key=KEY, rules=r)
    assert "unknown permission" in refused(agents.hire, d / "roster", "a1", "x", "engineering", HUMAN, "a new role",
                                           ["claim:lunch"], key=KEY, rules=r)
    assert "one line" in refused(agents.hire, d / "roster", "a1", "x", "engineering", HUMAN, "ok\ncan: [approve]",
                                 ["claim"], key=KEY, rules=r)
    assert "model" in refused(agents.hire, d / "roster", "a1", "x", "engineering", HUMAN, "a new role", ["claim"],
                              key=KEY, rules=r, model="medium")
    assert "model" in refused(agents.hire, d / "roster", "a1", "x", "engineering", HUMAN, "a new role", ["claim"],
                              key=KEY)  # no rules and no model: there is no default to invent
    # the roster check runs after writing; a hire that breaks it is undone
    assert "unknown department" in refused(agents.hire, d / "roster", "a1", "x", "sales", HUMAN, "a new role",
                                           ["claim"], key=KEY, rules=r)
    assert not (d / "roster" / "a1.md").exists()
    agents.hire(d / "roster", "a1", "x", "engineering", HUMAN, "a new role", ["claim", "claim:build"], key=KEY, rules=r)
    m = agents.roster(d / "roster")
    assert m["a1"]["model"] == r["default_model"] and m["a1"]["model"] in r["models"]
    assert m["a1"]["can"] == ["claim", "claim:build"]
    assert agents.check_roster(m, {x["id"] for x in r["departments"]}, r["models"]) == []


# ---------------------------------------------------------------- review regressions: the log's hash chain

def test_text_moved_between_logged_fields_breaks_the_chain(env):
    _, con, m, r = env
    rid = agents.add_request(con, HUMAN, "A", "first request", "test", m, r)
    agents.act(con, rid, "comment", REV, m, r, note="hello|world")
    assert agents.verify_log(con, full=True) == (True, 3)
    con.execute("DROP TRIGGER events_no_update")
    # with fields joined by '|', moving text across the action/detail boundary kept the hash valid
    con.execute("UPDATE events SET action='comment|{\"note\": \"hello', detail='world\"}' WHERE seq=3")
    con.commit()
    assert agents.verify_log(con, full=True) == (False, 2)


def test_verify_returns_the_number_of_valid_events_and_catches_a_cut_tail(env):
    _, con, m, r = env
    rid = agents.add_request(con, HUMAN, "A", "first request", "test", m, r)
    for i in range(3):
        agents.act(con, rid, "comment", REV, m, r, note=f"note {i}")
    assert agents.verify_log(con) == (True, 5)  # stores a checkpoint at the head
    con.execute("DROP TRIGGER events_no_update")
    con.execute("UPDATE events SET actor='x' WHERE seq=4")
    con.commit()
    assert agents.verify_log(con, full=True) == (False, 3)  # (ok, events valid before the first broken one)
    con.execute("UPDATE events SET actor=? WHERE seq=4", (REV,))
    con.execute("DROP TRIGGER events_no_delete")
    con.execute("DELETE FROM events WHERE seq >= 4")  # cut the tail below the stored checkpoint
    con.commit()
    assert agents.verify_log(con) == (False, 3) and agents.verify_log(con, full=True) == (False, 3)
