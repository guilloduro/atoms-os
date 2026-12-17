"""Acceptance checks for the requirements MCP server (atoms_os.claims.mcp_server). Synthetic data only."""
import hashlib
import io
import json
import shutil
from pathlib import Path

import pytest

from atoms_os.claims import mcp_server

EXAMPLE = Path(__file__).resolve().parents[1] / 'examples' / 'claims' / 'bracket-project'


@pytest.fixture
def project(tmp_path):
    p = tmp_path / 'proj'
    shutil.copytree(EXAMPLE, p, ignore=shutil.ignore_patterns('events.jsonl', 'requirements'))
    return p


def talk(project, *requests):
    stdin = io.StringIO(''.join((r if isinstance(r, str) else json.dumps(r)) + '\n' for r in requests))
    stdout = io.StringIO()
    mcp_server.serve(project, stdin, stdout)
    return [json.loads(line) for line in stdout.getvalue().splitlines()]


def call(project, name, arguments=None, ident=1):
    (resp,) = talk(project, {'jsonrpc': '2.0', 'id': ident, 'method': 'tools/call',
                             'params': {'name': name, 'arguments': arguments or {}}})
    result = resp['result']
    return result['isError'], (json.loads(result['content'][0]['text']) if not result['isError']
                               else result['content'][0]['text'])


def test_initialize_and_list_tools(project):
    init, tools = talk(project, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
                       {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                       {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
    assert init['result']['capabilities'] == {'tools': {}}
    assert [t['name'] for t in tools['result']['tools']] == [
        'requirements_list', 'requirements_check', 'requirements_propose']


def test_server_info_version_is_the_package_version(project, monkeypatch):
    import atoms_os
    monkeypatch.setattr(atoms_os, '__version__', '9.9.9-test')
    (init,) = talk(project, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
    assert init['result']['serverInfo'] == {'name': 'atoms-os-requirements', 'version': '9.9.9-test'}


def test_list_needs(project):
    err, out = call(project, 'requirements_list')
    assert not err
    assert [n['id'] for n in out['needs']] == ['N-001', 'N-002', 'N-003', 'N-004']
    digest = hashlib.sha256((project / 'needs' / 'bracket.toml').read_bytes()).hexdigest()
    assert {n['source_sha256'] for n in out['needs']} == {digest}
    assert out['proposals'] == []


def test_check_runs_the_deterministic_checker(project):
    err, out = call(project, 'requirements_check')
    assert not err
    assert out['claims'] == 6
    assert sorted(f['rule'] for f in out['findings']) == ['no_owner', 'overruled_but_used', 'soft_used_as_hard']
    assert not (project / 'events.jsonl').exists()   # the MCP check reads only; the CLI records runs


def test_propose_writes_a_separate_file_and_never_edits_the_baseline(project):
    baseline = {p: p.read_bytes() for p in (project / 'needs').glob('*.toml')}
    err, proposal = call(project, 'requirements_propose', {
        'statement': 'Lower the bracket first-frequency gate to 25 Hz (example)',
        'reason': 'Launcher A only recommends 35 Hz; the gate removes lighter designs (example)',
        'need_id': 'N-001', 'kind': 'design_choice', 'part_ids': ['P-001'], 'model_version': 2,
        'actor': 'agent:structures-engineer'})
    assert not err
    assert proposal['id'].startswith('RC-') and proposal['status'] == 'proposed'
    assert proposal['baseline_sha256'] == {p.name: hashlib.sha256(b).hexdigest() for p, b in baseline.items()}
    files = list((project / 'requirements' / 'changes').glob('RC-*.json'))
    assert [f.name for f in files] == [proposal['id'] + '.json']
    assert json.loads(files[0].read_text(encoding='utf-8')) == proposal
    events = (project / 'requirements' / 'events.jsonl').read_text(encoding='utf-8').splitlines()
    assert json.loads(events[0])['proposal'] == proposal['id']
    assert {p: p.read_bytes() for p in baseline} == baseline
    # The proposal is visible to the next agent.
    _, listing = call(project, 'requirements_list')
    assert [p['id'] for p in listing['proposals']] == [proposal['id']]


@pytest.mark.parametrize('arguments, message', [
    ({'reason': 'r'}, 'statement'),
    ({'statement': '  ', 'reason': 'r'}, 'statement'),
    ({'statement': 's', 'reason': 'r', 'owner': 'x'}, 'Unknown proposal fields'),
    ({'statement': 's', 'reason': 'r', 'kind': 'wish'}, 'kind'),
    ({'statement': 's', 'reason': 'r', 'model_version': True}, 'model_version'),
    ({'statement': 's', 'reason': 'r', 'model_version': 0}, 'model_version'),
    ({'statement': 's', 'reason': 'r', 'part_ids': 'P-1'}, 'part_ids'),
    ({'statement': 's', 'reason': 'r', 'source': 5}, 'source'),
])
def test_propose_validates_input(project, arguments, message):
    err, text = call(project, 'requirements_propose', arguments)
    assert err and message in text
    assert not (project / 'requirements').exists()


def test_protocol_errors(project):
    unknown_tool, unknown_method, bad_json = talk(
        project,
        {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'drop_table'}},
        {'jsonrpc': '2.0', 'id': 2, 'method': 'resources/list'},
        '{not json')
    assert unknown_tool['result']['isError']
    assert unknown_method['error']['code'] == -32601
    assert bad_json['id'] is None and bad_json['error']['code'] == -32700
