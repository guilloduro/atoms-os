"""atoms-os: an open, minimal operating system for engineering physical hardware with AI agents.

Modules (each usable alone):
    ledger       append-only, hash-chained event log (tamper-evident)
    claims       engineering claims and a deterministic conflict checker ("unknown knowns")
    experiments  every run is a recorded experiment; engine defects mark old results SUSPECT
    agents       a queue where language models write and deterministic code decides
    record       typed items and links checked against an ontology; every change says who and why
    gates        agent-harness hooks that enforce operating rules in code
    modelgraph   first-principles system model: one function = one physical quantity
    loop         goal -> versioned stages -> budgeted search -> checks -> release; stale and suspect runs
"""

__version__ = "0.1.0"
