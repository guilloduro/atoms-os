"""Requirements MCP server (stdio, JSON-RPC 2.0, one message per line).

Lets an AI agent read a project's needs, run the deterministic checker, and propose a change. The agent can
never edit the accepted baseline (``needs/*.toml``): a proposal is written as a new file
``requirements/changes/RC-<id>.json`` that records the sha256 of every baseline file it was made against, and one
line is appended to ``requirements/events.jsonl``. A person accepts a proposal by editing the needs file.

Tools:
  requirements_list     needs (with the file and its sha256) and existing proposals
  requirements_check    run atoms_os.claims.conflicts.check on the project (needs plus claims.toml adapters)
  requirements_propose  write a change proposal; does not touch the baseline

Run:
  python -m atoms_os.claims.mcp_server --project <folder>      (or set ATOMS_PROJECT; default: current folder)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tomllib
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO

from .conflicts import check, load_project
from .model import KINDS

PROTOCOL_VERSION = '2025-06-18'
MAX_LINE = 1_000_000
MAX_TEXT = 12_000

PROPOSE_FIELDS = {
    'statement': {'type': 'string'}, 'reason': {'type': 'string'}, 'need_id': {'type': 'string'},
    'source': {'type': 'string'}, 'verification': {'type': 'string'},
    'part_ids': {'type': 'array', 'items': {'type': 'string'}}, 'model_version': {'type': 'integer'},
    'parent_id': {'type': 'string'}, 'actor': {'type': 'string'},
    'kind': {'type': 'string', 'enum': sorted(KINDS)},
}

TOOLS = [
    {'name': 'requirements_list',
     'description': 'Read the project needs (baseline) and the proposed changes.',
     'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
    {'name': 'requirements_check',
     'description': 'Run the deterministic conflict checker on the project needs and listed tool files.',
     'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
    {'name': 'requirements_propose',
     'description': 'Create a requirement change proposal with why, sources and part links. '
                    'Does not change the accepted baseline.',
     'inputSchema': {'type': 'object', 'additionalProperties': False, 'required': ['statement', 'reason'],
                     'properties': PROPOSE_FIELDS}},
]


def _needs_files(project: Path) -> list[Path]:
    return sorted((project / 'needs').glob('*.toml'))


def list_needs(project: Path) -> list[dict]:
    out = []
    for path in _needs_files(project):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        for record in tomllib.loads(path.read_text(encoding='utf-8')).get('need', []):
            out.append(dict(record, source_file=path.name, source_sha256=digest))
    return out


def _validate_proposal(args: dict) -> None:
    unknown = set(args) - set(PROPOSE_FIELDS)
    if unknown:
        raise ValueError('Unknown proposal fields: ' + ', '.join(sorted(unknown)))
    for key in ('statement', 'reason'):
        if not isinstance(args.get(key), str) or not 1 <= len(args[key].strip()) <= MAX_TEXT:
            raise ValueError('Proposal needs ' + key)
    for key in ('need_id', 'source', 'verification', 'parent_id', 'actor'):
        if key in args and (not isinstance(args[key], str) or len(args[key]) > MAX_TEXT):
            raise ValueError('Invalid ' + key)
    if 'part_ids' in args and (not isinstance(args['part_ids'], list) or len(args['part_ids']) > 100
                               or any(not isinstance(i, str) or len(i) > 128 for i in args['part_ids'])):
        raise ValueError('Invalid part_ids')
    if 'model_version' in args and (isinstance(args['model_version'], bool)
                                    or not isinstance(args['model_version'], int) or args['model_version'] < 1):
        raise ValueError('Invalid model_version')
    if 'kind' in args and args['kind'] not in KINDS:
        raise ValueError('Invalid kind')


def propose(project: Path, args: dict) -> dict:
    """Write ``requirements/changes/RC-<id>.json`` and append an event. Never opens a needs file for writing."""
    _validate_proposal(args)
    ident = 'RC-' + uuid.uuid4().hex
    created = datetime.now(timezone.utc).isoformat(timespec='seconds')
    proposal = dict(args, id=ident, status='proposed', created_utc=created,
                    actor=args.get('actor', 'MCP client (unspecified actor)'),
                    kind=args.get('kind', 'assumption'),
                    baseline_sha256={p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                     for p in _needs_files(project)})
    folder = project / 'requirements' / 'changes'
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / (ident + '.json')).open('x', encoding='utf-8') as f:   # 'x': never overwrite
        json.dump(proposal, f, ensure_ascii=False, indent=2)
    with (project / 'requirements' / 'events.jsonl').open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event': 'requirement_change_proposed', 'proposal': ident, 'actor': proposal['actor'],
                            'reason': args['reason'], 'time_utc': created}, ensure_ascii=False) + '\n')
    return proposal


def run_tool(project: Path, name: str, args: dict) -> dict:
    if name == 'requirements_list':
        changes = project / 'requirements' / 'changes'
        return {'needs': list_needs(project),
                'proposals': [json.loads(p.read_text(encoding='utf-8')) for p in sorted(changes.glob('RC-*.json'))],
                'baseline': 'needs/*.toml', 'project': project.name}
    if name == 'requirements_check':
        if args:
            raise ValueError('requirements_check takes no arguments')
        claims, inputs = load_project(project)
        return {'claims': len(claims), 'findings': check(claims),
                'inputs': sorted(p.name for p in inputs), 'recorded': False}
    if name == 'requirements_propose':
        return propose(project, args)
    raise ValueError('Unknown tool: %s' % name)


def handle(project: Path, request: dict) -> dict | None:
    """Answer one JSON-RPC request. Returns None for notifications (no id)."""
    ident = request.get('id')
    if ident is None:
        return None
    method = request.get('method')
    params = request.get('params') or {}
    if method == 'initialize':
        # read at call time so the reported version is always the installed package's
        import atoms_os
        result = {'protocolVersion': PROTOCOL_VERSION, 'capabilities': {'tools': {}},
                  'serverInfo': {'name': 'atoms-os-requirements', 'version': atoms_os.__version__}}
    elif method == 'ping':
        result = {}
    elif method == 'tools/list':
        result = {'tools': TOOLS}
    elif method == 'tools/call':
        try:
            text = json.dumps(run_tool(project, params['name'], params.get('arguments') or {}), ensure_ascii=False)
            result = {'content': [{'type': 'text', 'text': text}], 'isError': False}
        except Exception as error:   # tool errors are reported to the agent, not raised
            result = {'content': [{'type': 'text', 'text': str(error)}], 'isError': True}
    else:
        return {'jsonrpc': '2.0', 'id': ident, 'error': {'code': -32601, 'message': 'Method not found: %s' % method}}
    return {'jsonrpc': '2.0', 'id': ident, 'result': result}


def serve(project: Path, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> None:
    for line in stdin:
        if not line.strip() or len(line) > MAX_LINE:
            continue
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError('request must be a JSON object')
        except ValueError as error:
            response = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': str(error)}}
        else:
            response = handle(project, request)
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + '\n')
            stdout.flush()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog='python -m atoms_os.claims.mcp_server')
    ap.add_argument('--project', default=os.environ.get('ATOMS_PROJECT', '.'),
                    help='project folder (default: $ATOMS_PROJECT or the current folder)')
    a = ap.parse_args(argv)
    serve(Path(a.project).resolve())
    return 0


if __name__ == '__main__':
    sys.exit(main())
