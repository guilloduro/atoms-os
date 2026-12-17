"""Conflict checker: finds unknown knowns. Deterministic: same claims in, same findings out, no model calls.

Rules:
  value_conflict      same quantity, same conditions, same unit, different value or operator
  unit_mismatch       same quantity and conditions stated in different units (flagged for a person to compare;
                      no unit conversion is guessed)
  soft_used_as_hard   a recommendation or assumption that a tool uses as a gate (question every requirement)
  no_owner            no named owner: a requirement comes from a person or role who can be asked why
  no_source           no source to check it against
  overruled_but_used  the owner decided a need is not binding (binding = false), but a tool still gates on the
                      same quantity under the same conditions: the decision has not reached the tool

Conditions (``applies_to``) are compared as a set of comma-separated words, ignoring case, order and spacing.
Different conditions mean different claims: 35 Hz for a secondary-structure mode and 20 Hz for the primary mode
are not in conflict.

Run:
  python -m atoms_os.claims.conflicts <project folder> [--adapter NAME=PATH ...] [--events FILE] [--no-fail]

Exit status: 0 when there are no findings, 1 when there is at least one (so a CI step fails), 2 for a usage
error. ``--no-fail`` always exits 0 after a successful run (report only).

The project folder holds ``needs/*.toml`` and, optionally, ``claims.toml`` listing tool files to read::

  [[adapter]]
  name = "example_sizer_json"
  path = "tools/design.json"      # relative to the project folder

Each run prints one JSON line per finding and appends one ``check_run`` event (time, code version, sha256 of
every input, counts, findings) to ``<project>/events.jsonl``. The checker never edits the inputs.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import subprocess
import sys
import tomllib
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .adapters import get_adapter
from .model import Claim, load_needs

TOOL = 'atoms_os.claims.conflicts'
PROJECT_CONFIG = 'claims.toml'


def conditions(text: str) -> tuple[str, ...]:
    """Normalise ``applies_to`` into a sorted tuple of condition words."""
    return tuple(sorted({' '.join(part.lower().split()) for part in text.split(',') if part.strip()}))


def check(claims: list[Claim]) -> list[dict]:
    """Apply every rule to ``claims`` and return the findings in a stable order."""
    found = []
    groups: dict[tuple, list[Claim]] = defaultdict(list)
    for c in claims:
        groups[(c.quantity, conditions(c.applies_to))].append(c)
    for (quantity, conds), cs in sorted(groups.items()):
        units = sorted({c.unit for c in cs})
        if len(units) > 1:
            found.append({'rule': 'unit_mismatch', 'quantity': quantity, 'conditions': list(conds),
                          'claims': sorted(c.id for c in cs), 'units': units})
            continue
        if len({(c.op, c.value) for c in cs}) > 1:
            found.append({'rule': 'value_conflict', 'quantity': quantity, 'conditions': list(conds),
                          'claims': sorted(c.id for c in cs),
                          'values': sorted('%s %s %g %s' % (c.id, c.op, c.value, c.unit) for c in cs)})
    # Needs the owner ruled non-binding, keyed by what they are about. If two such needs share a key, the one
    # with the smallest id is reported, so the output does not depend on input order.
    overruled: dict[tuple, Claim] = {}
    for c in sorted(claims, key=lambda c: c.id):
        if c.binding is False:
            overruled.setdefault((c.quantity, conditions(c.applies_to)), c)
    for c in sorted(claims, key=lambda c: c.id):
        need = overruled.get((c.quantity, conditions(c.applies_to)))
        if need is not None and c.used_as and c.id != need.id:
            found.append({'rule': 'overruled_but_used', 'quantity': c.quantity, 'claims': sorted([need.id, c.id]),
                          'used_as': c.used_as, 'decision': need.decision or 'binding = false on ' + need.id})
        if c.kind in ('recommendation', 'assumption') and c.used_as:
            found.append({'rule': 'soft_used_as_hard', 'quantity': c.quantity, 'claims': [c.id], 'kind': c.kind,
                          'used_as': c.used_as, 'value': '%s %g %s' % (c.op, c.value, c.unit), 'source': c.source})
        if not c.owner.strip():
            found.append({'rule': 'no_owner', 'quantity': c.quantity, 'claims': [c.id]})
        if not c.source.strip():
            found.append({'rule': 'no_source', 'quantity': c.quantity, 'claims': [c.id]})
    return found


def _label(path: Path, project: Path) -> str:
    """Path as recorded in events and on claims: relative to the project when inside it, POSIX separators."""
    try:
        return path.resolve().relative_to(project.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def load_project(project: str | Path, extra_adapters: list[tuple[str, str | Path]] = ()) -> tuple[list[Claim], list[Path]]:
    """Read every claim of a project: ``needs/*.toml``, then tool files listed in ``claims.toml``, then
    ``extra_adapters`` given as (adapter name, path) pairs. Returns the claims and the input files read."""
    project = Path(project)
    inputs: list[Path] = []
    claims: list[Claim] = []
    for p in sorted((project / 'needs').glob('*.toml')):
        inputs.append(p)
        claims += load_needs(p, origin=_label(p, project))
    pairs: list[tuple[str, Path]] = []
    config = project / PROJECT_CONFIG
    if config.is_file():
        inputs.append(config)
        for entry in tomllib.loads(config.read_text(encoding='utf-8')).get('adapter', []):
            if 'name' not in entry or 'path' not in entry:
                raise ValueError('%s: every [[adapter]] needs name and path' % PROJECT_CONFIG)
            pairs.append((entry['name'], project / entry['path']))
    pairs += [(name, Path(path)) for name, path in extra_adapters]
    for name, path in pairs:
        adapter = get_adapter(name)
        inputs.append(path)
        claims += [dataclasses.replace(c, origin=_label(path, project)) for c in adapter(path)]
    return claims, inputs


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def code_version() -> dict:
    """Which code produced a result: package version, git commit when this file is tracked in a git checkout
    (with ``+uncommitted`` if the package folder has local changes), and sha256 of the checker's own sources so
    the version is known even outside git."""
    from atoms_os import __version__
    here = Path(__file__).resolve().parent
    version = {'package': __version__,
               'sources_sha256': {p.name: _sha256(p) for p in sorted(here.glob('*.py'))}}
    try:
        tracked = subprocess.run(['git', '-C', str(here), 'ls-files', '--error-unmatch', Path(__file__).name],
                                 capture_output=True, text=True)
        if tracked.returncode == 0:
            sha = subprocess.run(['git', '-C', str(here), 'rev-parse', '--short', 'HEAD'],
                                 capture_output=True, text=True).stdout.strip()
            dirty = subprocess.run(['git', '-C', str(here), 'status', '--porcelain', '--', '.'],
                                   capture_output=True, text=True).stdout.strip()
            version['git'] = sha + ('+uncommitted' if dirty else '')
    except OSError:
        pass
    return version


def run(project: str | Path, extra_adapters: list[tuple[str, str | Path]] = (),
        events: str | Path | None = None) -> dict:
    """Check a project and append one ``check_run`` event. Returns the event."""
    project = Path(project)
    if not project.is_dir():
        raise FileNotFoundError('project folder not found: %s' % project)
    claims, inputs = load_project(project, extra_adapters)
    findings = check(claims)
    event = {'time_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'event': 'check_run',
             'tool': TOOL, 'by': TOOL + ' (deterministic)', 'code_version': code_version(),
             'inputs': {_label(p, project): _sha256(p) for p in inputs},
             'claims': len(claims),
             'findings': {r: sum(f['rule'] == r for f in findings) for r in sorted({f['rule'] for f in findings})},
             'detail': findings}
    events_path = Path(events) if events else project / 'events.jsonl'
    events_path.parent.mkdir(parents=True, exist_ok=True)
    with open(events_path, 'a', encoding='utf-8') as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + '\n')
    event['events_file'] = events_path.as_posix()
    return event


def _adapter_arg(text: str) -> tuple[str, str]:
    name, sep, path = text.partition('=')
    if not sep or not name or not path:
        raise argparse.ArgumentTypeError('expected NAME=PATH, got %r' % text)
    return name, path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog='python -m atoms_os.claims.conflicts', description=__doc__.split('\n')[0])
    ap.add_argument('project', help='project folder with needs/*.toml')
    ap.add_argument('--adapter', action='append', default=[], type=_adapter_arg, metavar='NAME=PATH',
                    help='also read a tool file with a registered adapter (repeatable)')
    ap.add_argument('--events', help='events file to append to (default: <project>/events.jsonl)')
    ap.add_argument('--no-fail', action='store_true',
                    help='exit 0 even when there are findings (default: exit 1 on any finding)')
    a = ap.parse_args(argv)
    try:
        event = run(a.project, a.adapter, a.events)
    except FileNotFoundError as e:
        print(e, file=sys.stderr)
        return 2
    for f in event['detail']:
        print(json.dumps(f, ensure_ascii=False))
    print('%d claims, %d findings -> %s' % (event['claims'], len(event['detail']), event['events_file']))
    return 1 if event['detail'] and not a.no_fail else 0


if __name__ == '__main__':
    sys.exit(main())
