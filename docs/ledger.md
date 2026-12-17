# Ledger: an append-only, hash-chained event log

## The idea

Engineering work with AI agents produces many small facts: a simulation ran, a check passed, a requirement got an
owner, a commit was pushed. If those facts live in chat transcripts and loose files, nobody can later say what
happened, in what order, or whether a record was changed after the fact. The ledger is one ordered stream of such
events that every tool and agent writes to, and that anyone can audit.

It is deliberately small. Events go into one SQLite table. Triggers refuse `UPDATE` and `DELETE`, and every row
carries a SHA-256 hash over the previous row's hash, its own fields and its write time, so an edit made behind the
database's back breaks the chain at that row and `verify()` says where. Importers can be re-run safely because an
event may carry a `source_key`; a second event with the same key is ignored.

What the chain cannot show on its own: someone who can write the file can rebuild the whole chain, and deleting the
newest events (cutting the tail) leaves a shorter chain that still checks out. Both are detectable only against an
anchor (event count and head hash) that was kept somewhere else; see "Anchors" below.

### Hash encoding (version 2)

    hash = sha256(json.dumps([2, prev_hash, time, actor, action, subject, summary, verdict,
                              metrics, artifacts, detail, source_key, recorded],
                             ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8"))

The fields are hashed as one canonical JSON array, so `None` and `""` give different hashes and text cannot move from
one field into the next without changing the hash. `metrics`, `artifacts` and `detail` are stored (and hashed) as
JSON text with sorted keys. The first row of a chain has `prev_hash = "genesis"`. The version number is the first
element of the array and is also stored in the table `ledger_meta` (`key = 'hash_version'`). `HASH_VERSION = 2` in
the code. Version 1 joined the fields with `"|"`, which was ambiguous; it is not supported: `emit` refuses to append
to a version 1 ledger and `verify` reports it.

## What is built and tested

`src/atoms_os/ledger.py` (stdlib only):

| call | what it does |
|---|---|
| `emit(actor, action, subject, summary, verdict=None, metrics=None, artifacts=(), detail=None, source_key=None, time=None, db=None, root=None, mirror=True)` | append one event; returns its sequence number, or `None` if `source_key` was already recorded |
| `events(limit=None, db=None)` | all events in sequence (write) order, JSON fields decoded |
| `verify(db=None, expected_head=None, expected_count=None)` | `(ok, n_valid)`: `ok` is False if `audit` finds anything; `n_valid` counts the events that check out before the first broken one |
| `audit(db=None, expected_head=None, expected_count=None)` | `{ok, valid, count, head, hash_version, findings}`: the list of problems found |
| `anchor(db=None, out=None)` | `{hash_version, count, head, time}` of a ledger that verifies; with `out`, also appended as one JSON line to that file |
| `load_anchor(path)` | the last anchor in a JSON Lines anchor file |
| `file_digest(path, root=None)` | `{path, sha256 (16 hex), bytes}` for referencing artifacts |
| `default_db()` | the default ledger path (rule below) |

- Writes run inside `BEGIN IMMEDIATE`, so concurrent writers cannot chain two events onto the same predecessor.
- `verify`, `audit` and `events` open the file read-only. They never create tables or recreate triggers, so a removed
  trigger stays visible and is reported as a finding.
- `audit` findings: a broken chain (and where), a missing `ledger_no_update` or `ledger_no_delete` trigger, an
  unsupported hash version, and, with an anchor, fewer events than the anchor's count (truncation) or an event at the
  anchor's position whose hash differs (rewritten, or truncated and appended to).
- Each event is also appended to `ledger.jsonl` next to the database, a plain-text mirror that is easy to grep or
  diff (disable with `mirror=False`). The SQLite file is the source of truth; the mirror is not checked.
- Times the ledger writes (`recorded`, and `time` when not given) are UTC ISO 8601 with `+00:00`. A `time` passed to
  `emit` is stored as given.
- `file_digest` stores paths relative to `root` (default: the current directory); a file outside `root` is stored
  by its file name only, so no absolute local path enters the ledger. `emit(artifacts=...)` uses it with `root`.
- Reading a ledger that does not exist returns nothing and does not create the file.
- CLI: `python -m atoms_os.ledger verify [--db PATH] [--anchor FILE | --expect-head HASH --expect-count N]` (exit 1
  on any finding, each printed on its own line), `python -m atoms_os.ledger anchor [--db PATH] [--out FILE]` and
  `python -m atoms_os.ledger tail [N] [--db PATH]`.

### Default location (one rule for the whole package)

The `db` argument, else `ATOMS_LEDGER_DB`, else `$CLAUDE_PROJECT_DIR/.atoms/ledger.sqlite` when `CLAUDE_PROJECT_DIR`
is set, else `./.atoms/ledger.sqlite` under the current directory. `ledger.default_db()` implements it; the hooks in
`atoms_os.gates` (activity feed, subagent gate, push trace) call it, so they all find the same file.

### Anchors: detecting a cut tail or a rebuilt chain

    a = ledger.anchor(out="somewhere-else/anchors.jsonl")   # {"count": 41, "head": "9f2c...", ...}
    ...
    ok, n = ledger.verify(expected_head=a["head"], expected_count=a["count"])

    python -m atoms_os.ledger anchor --out somewhere-else/anchors.jsonl
    python -m atoms_os.ledger verify --anchor somewhere-else/anchors.jsonl

A ledger that grew after the anchor still verifies. The protection is only as good as the place the anchor is kept:
an anchor file next to the ledger, writable by the same people or agents, protects nothing. Keep it where the
ledger's writers cannot change it (a commit message or tag, a ticket, another machine). Without an anchor, deleting
the newest events is not detectable.

Tests: `tests/test_ledger.py`, 20 tests (chain, idempotency, refused UPDATE/DELETE, tamper detection on a copy,
JSONL mirror, artifact digests, default location, missing ledger, four concurrent writers, CLI; canonical hash
encoding, text moved between fields, `NULL` changed to `""`, read-only verify reporting a removed trigger, tail
truncation against an anchor, anchor file and CLI, order by sequence, UTC times, project-dir default, no absolute
paths from `file_digest`).

    python -m pytest tests/test_ledger.py -q -p no:cacheprovider

Other modules use it: `atoms_os.gates.push_trace` writes pushes into it, and `atoms_os.gates.activity_hook` keeps its
telemetry table in the same file.

## Run the example

    python examples/ledger/demo.py

It records three synthetic events about an example bracket (one re-import is ignored), verifies the chain, shows that
an `UPDATE` is refused, edits a copy with the trigger removed and shows the findings (removed trigger, broken event),
then deletes the newest event from another copy: without an anchor it still verifies, against the anchor it is
reported as truncated. Add `--keep DIR` to keep the files.

## Limitations

- Tamper-evident, not tamper-proof: anyone who can write the file can rebuild the whole chain or cut its tail. Both
  are detectable only against an anchor kept elsewhere; the module produces and checks anchors but does not store
  them anywhere safe for you.
- The `activity` table that the gates keep in the same file is append-only by trigger but not hash-chained.
- One SQLite file on one machine. There is no replication or multi-machine merge.
- `events()` loads everything into memory; fine for tens of thousands of events, not for millions.
- The ledger and its `.jsonl` mirror hold your own project data. Keep `.atoms/` out of version control unless you mean
  to publish it.

## Next

- A ready-made place for anchors (for example a signed git tag written by a hook).
- Importers as small plug-ins (test runs, verification logs, git history) instead of code in this module.
- A read-only local timeline view over `events()` and the activity table.
- Query helpers (by subject, action, time range) once real use shows which are needed.
