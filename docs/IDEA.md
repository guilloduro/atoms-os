# The idea

atoms-os is an attempt at an operating system for companies that build physical hardware with AI agents doing a
large share of the engineering work. This document says what problem it addresses and which principles shaped it.
The code in this repository is the first, small, tested slice of that idea. It will evolve.

## The problem

A hardware program runs on numbers: a first natural frequency, a mass budget, a heat load, a supplier lead time.
Each number came from somewhere: a launcher user guide, a simulation, a test, a decision in a meeting. In most
teams those numbers live in spreadsheets, scripts, chat threads and slide decks. Five things then go wrong, and
they go wrong faster when AI agents produce work at machine speed.

1. **The model and the picture drift apart.** The diagram on the wall says one thing, the script says another.
2. **Unknown knowns.** The answer is already in your own files, so nobody looks. A recommendation from one document
   becomes a hard gate in a tool; a requirement the owner already relaxed is still enforced somewhere else.
3. **Results without lineage.** Nobody can say which code version produced a plot, or which results were computed
   on a version that later turned out to have a physics bug.
4. **Agents without governance.** An agent can claim work nobody approved, or a rule exists only as a sentence in a
   prompt that the model may ignore.
5. **Rules that nothing enforces.** "Every requirement needs an owner" written in a README is a wish, not a gate.

## Principles

- **Language models write; deterministic code decides.** Agents draft, translate and summarise. Permissions,
  routing, state transitions and pass/fail verdicts are decided by plain code that anyone can read and test.
- **A rule in Markdown is not an implemented gate.** If a rule matters, it is code that refuses the action, and it
  has a test.
- **Every number has an owner, a unit and a source.** A requirement cannot carry a numeric limit until it has a
  named owner and a reason. The owner is a role or a person, never "the tool".
- **Question, delete, simplify, accelerate, automate, in that order.** The five-step engineering algorithm is
  injected into every agent prompt, so agents apply it before they build anything.
- **Every run is a recorded experiment.** Plan it before it runs (question, why, who asked, what result would
  decide it). Record it with the exact code fingerprint. When a defect is found in the engine, every result
  computed on the bad version is marked suspect until it is re-run.
- **Append-only and hash-chained.** History is never edited. Corrections are new entries. Tampering is detectable.
- **The model is the code, and the picture is read from the code.** One function is one physical quantity, with
  its unit, equation and source. The graph you look at is generated from that code, so the two cannot drift.
- **Physics first, precedent second.** Another company's design is evidence that something can be built, not the
  reason to build it.

## How the pieces fit

```
          people and agents
                 |
          loop    (goal approved by a person -> versioned stages -> budgeted
                 |  search -> checks -> release; stale when a method changes)
                 |
          agents  (queue: requests, human approval, routing rules as data)
                 |
          gates   (agent-harness hooks: rules enforced on every prompt and tool call)
                 |
   +-------------+--------------+-----------------+
   |             |              |                 |
 record       claims       experiments        modelgraph
 (typed       (numbers     (plan -> run ->     (first-principles
  items and    with owners, record; engine      model: one function
  links,       conflict     defects mark        = one quantity)
  impact)      checker)     results SUSPECT)
   |             |              |                 |
   +-------------+------ ledger +-----------------+
             (append-only, hash-chained events)
```

Each module works on its own. Together they are meant to become one connected record of a hardware program:
what is required, by whom and why; what was designed; what was computed, on which code, and whether it can still
be trusted; who decided what; and which agent did which piece of work.

## Where this came from

These modules were extracted from a working system built between October and December 2026 while designing
physical hardware with a team of AI agents. The product-specific engines, designs and data from that work stay
private; what is here is the generic part, rewritten with synthetic examples.

## What it is not (yet)

It is not a finished platform, a CAD tool, or a replacement for a requirements tool. There is no multi-user
server, no access control beyond the gates shown here, and no hosted database. The roadmap in the README lists
what comes next.
