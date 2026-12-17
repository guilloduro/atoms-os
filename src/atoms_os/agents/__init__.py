"""atoms_os.agents: a request queue where language models write and deterministic code decides.

    roster     members (people and agents) as Markdown files with front matter; hiring = writing the file
    routing    rules.json -> kind, assignee, model, effort, priority; the rules version is stamped on every routing event
    workqueue  SQLite queue with a fixed state machine, a human approval gate, a hash-chained append-only log,
               and the work order by Smith's rule
    staff_id   8-digit staff numbers: keyed Feistel permutation + Damm check digit
    staffing   team sheets: select 1..n profiles and a lead; the original prompt passes through byte for byte

See docs/agents.md.
"""
from .workqueue import (OPEN, STATES, TRANSITIONS, act, add_request, anchor_head, attach, connect, feedback, history,
                        next_for, order_queue, record, standing, stalled, today, verify_log, wspt_score)
from .roster import Refused, check_roster, hire, remember, roster
from .routing import approvers, classify, evaluate_routing, load_rules

__all__ = ["OPEN", "STATES", "TRANSITIONS", "Refused", "act", "add_request", "anchor_head", "approvers", "attach",
           "check_roster", "classify", "connect", "evaluate_routing", "feedback", "hire", "history", "load_rules",
           "next_for", "order_queue", "record", "remember", "roster", "stalled", "standing", "today", "verify_log",
           "wspt_score"]
