"""Acceptance checks for atoms_os.claims: the claim model, the needs loader, adapters and the conflict checker.

All values are synthetic example values.
"""
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from atoms_os.claims import adapters, conflicts
from atoms_os.claims.adapters import from_example_sizer_design, get_adapter, register_adapter
from atoms_os.claims.model import Claim, kind_from_text, load_needs

EXAMPLE = Path(__file__).resolve().parents[1] / 'examples' / 'claims' / 'bracket-project'


def claim(**kw):
    base = dict(id='N-1', quantity='first_natural_frequency', applies_to='secondary structure, launch', op='>=',
                value=35.0, unit='Hz', kind='requirement', owner='structures-engineer', source='doc p.1',
                used_as=None, origin='test', binding=None)
    base.update(kw)
    return Claim(**base)


def rules(found):
    return [f['rule'] for f in found]


# --- Rules -----------------------------------------------------------------------------------------------------

def test_different_conditions_are_not_a_conflict():
    # 35 Hz for secondary structure and 20 Hz for the primary mode are different claims.
    found = conflicts.check([claim(), claim(id='N-2', applies_to='primary structure, launch', value=20.0)])
    assert 'value_conflict' not in rules(found)


def test_same_quantity_and_conditions_with_different_values_conflict():
    found = conflicts.check([claim(), claim(id='N-2', value=40.0, source='other doc p.9')])
    hits = [f for f in found if f['rule'] == 'value_conflict']
    assert len(hits) == 1
    assert set(hits[0]['claims']) == {'N-1', 'N-2'}
    assert hits[0]['values'] == ['N-1 >= 35 Hz', 'N-2 >= 40 Hz']


def test_different_operator_is_a_conflict():
    found = conflicts.check([claim(), claim(id='N-2', op='<=')])
    assert rules(found) == ['value_conflict']


def test_same_value_same_conditions_is_not_a_conflict():
    assert conflicts.check([claim(), claim(id='N-2')]) == []


def test_condition_matching_ignores_case_order_and_spaces():
    found = conflicts.check([claim(), claim(id='N-2', applies_to='Launch,  Secondary Structure', value=40.0)])
    assert rules(found).count('value_conflict') == 1


def test_conditions_normalisation():
    assert conflicts.conditions(' Launch ,secondary   structure,, ') == ('launch', 'secondary structure')


def test_unit_mismatch_is_flagged_not_compared():
    found = conflicts.check([claim(), claim(id='N-2', unit='rad/s', value=219.9)])
    assert [r for r in rules(found) if r in ('value_conflict', 'unit_mismatch')] == ['unit_mismatch']


def test_recommendation_or_assumption_used_as_hard_gate_is_questioned():
    assert rules(conflicts.check([claim(kind='recommendation', used_as='hard gate')])) == ['soft_used_as_hard']
    assert rules(conflicts.check([claim(kind='assumption', used_as='load for margins')])) == ['soft_used_as_hard']
    # A recommendation that is only stated, not used, is not a finding.
    assert conflicts.check([claim(kind='recommendation')]) == []


def test_missing_owner_or_source_is_reported():
    found = conflicts.check([claim(owner=''), claim(id='N-2', applies_to='x', source='  ')])
    assert sorted(rules(found)) == ['no_owner', 'no_source']


def test_tool_still_gating_on_an_overruled_need_is_flagged():
    need = claim(kind='recommendation', binding=False, decision='D-1: not binding')
    tool = claim(id='design.json:f1', kind='requirement', used_as='hard gate')
    found = conflicts.check([need, tool])
    hit = [f for f in found if f['rule'] == 'overruled_but_used']
    assert len(hit) == 1
    assert hit[0]['claims'] == ['N-1', 'design.json:f1']
    assert hit[0]['decision'] == 'D-1: not binding'
    # The overruled need on its own is not a finding.
    assert 'overruled_but_used' not in rules(conflicts.check([claim(binding=False)]))
    # A tool using the same quantity under other conditions has not ignored the decision.
    other = claim(id='design.json:f1', applies_to='primary structure', used_as='hard gate')
    assert 'overruled_but_used' not in rules(conflicts.check([need, other]))


def test_check_is_deterministic():
    cs = [claim(), claim(id='N-2', value=40.0), claim(id='N-3', kind='assumption', used_as='gate', applies_to='y'),
          claim(id='N-4', binding=False, applies_to='z'), claim(id='N-5', binding=False, applies_to='z', value=9.0),
          claim(id='T-1', applies_to='z', used_as='gate')]
    assert json.dumps(conflicts.check(cs)) == json.dumps(conflicts.check(list(reversed(cs))))


# --- Needs loader ----------------------------------------------------------------------------------------------

NEED = ('[[need]]\nid="N-a"\nquantity="q"\napplies_to="c"\nop=">="\nvalue=1\nunit="Hz"\n'
        'kind="requirement"\nowner="o"\nsource="s"\n')


def test_needs_file_loads(tmp_path):
    p = tmp_path / 'n.toml'
    p.write_text(NEED + 'used_as="gate"\nbinding=false\ndecision="D-1"\nstatement="extra keys are fine"\n',
                 encoding='utf-8')
    (c,) = load_needs(p)
    assert (c.id, c.value, c.used_as, c.binding, c.decision) == ('N-a', 1.0, 'gate', False, 'D-1')
    assert isinstance(c.value, float)
    assert c.origin == str(p)
    assert load_needs(p, origin='needs/n.toml')[0].origin == 'needs/n.toml'


@pytest.mark.parametrize('text, message', [
    ('[[need]]\nid="N-b"\nquantity="q"\n', 'misses'),
    (NEED.replace('requirement', 'wish'), 'unknown kind'),
    (NEED.replace('value=1', 'value="35"'), 'must be a number'),
    (NEED.replace('value=1', 'value=true'), 'must be a number'),
    (NEED + 'binding="no"\n', 'binding'),
])
def test_needs_file_refuses_incomplete_or_wrong_entries(tmp_path, text, message):
    p = tmp_path / 'n.toml'
    p.write_text(text, encoding='utf-8')
    with pytest.raises(ValueError, match=message):
        load_needs(p)


def test_empty_owner_loads_so_the_checker_can_report_it(tmp_path):
    p = tmp_path / 'n.toml'
    p.write_text(NEED.replace('owner="o"', 'owner=""'), encoding='utf-8')
    assert rules(conflicts.check(load_needs(p))) == ['no_owner']


def test_kind_from_text():
    assert kind_from_text('ASSUMPTION: screening margin') == 'assumption'
    assert kind_from_text('Guide sec. 4.1, recommendation') == 'recommendation'
    assert kind_from_text('the recommended minimum') == 'recommendation'
    assert kind_from_text('Budget line 14') == 'requirement'


# --- Adapters --------------------------------------------------------------------------------------------------

def test_example_adapter_reads_kind_owner_and_skips_missing_keys(tmp_path):
    p = tmp_path / 'design.json'
    p.write_text(json.dumps({'requirements': {
        'f1_min_Hz': {'value': 35, 'status': 'Guide sec. 4.1, recommendation', 'owner': 'structures-engineer'},
        'mass_max_kg': {'value': 0.3, 'status': 'ASSUMPTION: allocation not yet set'},
        'unknown_key': {'value': 1}}}), encoding='utf-8')
    got = {c.quantity: c for c in from_example_sizer_design(p)}
    assert set(got) == {'first_natural_frequency', 'bracket_mass'}
    f1, mass = got['first_natural_frequency'], got['bracket_mass']
    assert (f1.kind, f1.owner, f1.value, f1.id) == ('recommendation', 'structures-engineer', 35.0, 'design.json:f1_min_Hz')
    assert f1.used_as
    assert (mass.kind, mass.owner) == ('assumption', '')
    p.write_text(json.dumps({'requirements': {}}), encoding='utf-8')
    assert from_example_sizer_design(p) == []


def test_registry(monkeypatch):
    monkeypatch.setattr(adapters, '_ADAPTERS', dict(adapters._ADAPTERS))
    assert get_adapter('example_sizer_json') is from_example_sizer_design

    @register_adapter('toy')
    def toy(path):
        return []

    assert get_adapter('toy') is toy
    register_adapter('toy', toy)   # registering the same function again is harmless
    with pytest.raises(ValueError, match='already registered'):
        register_adapter('toy', lambda path: [])
    with pytest.raises(KeyError, match='unknown adapter'):
        get_adapter('missing')


def test_adapter_found_through_entry_point(monkeypatch):
    monkeypatch.setattr(adapters, '_ADAPTERS', dict(adapters._ADAPTERS))

    def plugin(path):
        return [claim(id='plugin:1')]

    class EntryPoint:
        name = 'plugin_json'

        def load(self):
            return plugin

    import importlib.metadata
    seen = {}

    def fake_entry_points(**kw):
        seen.update(kw)
        return [EntryPoint()] if kw.get('name') == 'plugin_json' else []

    monkeypatch.setattr(importlib.metadata, 'entry_points', fake_entry_points)
    assert get_adapter('plugin_json') is plugin
    assert seen['group'] == 'atoms_os.claims.adapters'


# --- Project run and event record ------------------------------------------------------------------------------

def make_project(tmp_path):
    project = tmp_path / 'proj'
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns('events.jsonl', 'requirements'))
    return project


def test_example_project_findings(tmp_path):
    claims, inputs = conflicts.load_project(make_project(tmp_path))
    assert len(claims) == 6
    assert [p.name for p in inputs] == ['bracket.toml', 'claims.toml', 'design.json']
    found = conflicts.check(claims)
    assert [(f['rule'], f['claims']) for f in found] == [
        ('no_owner', ['N-004']),
        ('soft_used_as_hard', ['design.json:f1_min_Hz']),
        ('overruled_but_used', ['N-003', 'design.json:mass_max_kg']),
    ]
    # Launcher A (secondary structure) and Launcher B (primary mode) are not in conflict.
    assert 'value_conflict' not in rules(found)
    # Origins are project-relative, never absolute machine paths.
    assert {c.origin for c in claims} == {'needs/bracket.toml', 'tools/design.json'}


def test_run_appends_one_event_per_run_and_never_edits_inputs(tmp_path):
    project = make_project(tmp_path)
    before = {p: p.read_bytes() for p in project.rglob('*') if p.is_file()}
    e1 = conflicts.run(project)
    e2 = conflicts.run(project)
    lines = (project / 'events.jsonl').read_text(encoding='utf-8').splitlines()
    assert len(lines) == 2
    event = json.loads(lines[0])
    assert event['event'] == 'check_run'
    assert event['claims'] == 6
    assert event['findings'] == {'no_owner': 1, 'overruled_but_used': 1, 'soft_used_as_hard': 1}
    assert event['inputs'] == {
        rel: hashlib.sha256((project / rel).read_bytes()).hexdigest()
        for rel in ('needs/bracket.toml', 'claims.toml', 'tools/design.json')}
    assert event['code_version']['package']
    assert set(event['code_version']['sources_sha256']) >= {'conflicts.py', 'model.py', 'adapters.py'}
    assert e1['detail'] == e2['detail']
    assert {p: p.read_bytes() for p in before} == before


def test_run_writes_to_a_chosen_events_file(tmp_path):
    project = make_project(tmp_path)
    out = tmp_path / 'log' / 'checks.jsonl'
    conflicts.run(project, events=out)
    assert len(out.read_text(encoding='utf-8').splitlines()) == 1
    assert not (project / 'events.jsonl').exists()


def test_main_with_extra_adapter(tmp_path, capsys):
    project = tmp_path / 'p'
    (project / 'needs').mkdir(parents=True)
    (project / 'needs' / 'n.toml').write_text(
        NEED.replace('quantity="q"', 'quantity="bracket_mass"').replace('applies_to="c"', 'applies_to="bracket, flight hardware"')
        .replace('unit="Hz"', 'unit="kg"').replace('value=1', 'value=0.25').replace('op=">="', 'op="<="'),
        encoding='utf-8')
    design = tmp_path / 'elsewhere' / 'design.json'
    design.parent.mkdir()
    design.write_text(json.dumps({'requirements': {'mass_max_kg': {'value': 0.3, 'status': 'budget', 'owner': 'o'}}}),
                      encoding='utf-8')
    assert conflicts.main([str(project), '--adapter', 'example_sizer_json=' + str(design)]) == 1
    out = capsys.readouterr().out.splitlines()
    assert json.loads(out[0])['rule'] == 'value_conflict'
    assert out[-1].startswith('2 claims, 1 findings')
    event = json.loads((project / 'events.jsonl').read_text(encoding='utf-8'))
    assert design.as_posix() in event['inputs']


def test_main_rejects_malformed_adapter_argument(tmp_path):
    with pytest.raises(SystemExit):
        conflicts.main([str(tmp_path), '--adapter', 'no-equals-sign'])


def test_project_config_needs_name_and_path(tmp_path):
    (tmp_path / 'needs').mkdir()
    (tmp_path / 'claims.toml').write_text('[[adapter]]\nname = "example_sizer_json"\n', encoding='utf-8')
    with pytest.raises(ValueError, match='name and path'):
        conflicts.load_project(tmp_path)


def test_empty_project_has_no_claims(tmp_path):
    assert conflicts.load_project(tmp_path) == ([], [])


# --- Exit status, for CI ---------------------------------------------------------------------------------------

def test_main_exits_1_when_there_are_findings(tmp_path, capsys):
    project = make_project(tmp_path)
    assert conflicts.main([str(project)]) == 1
    assert capsys.readouterr().out.splitlines()[-1].startswith('6 claims, 3 findings')


def test_main_exits_0_when_clean(tmp_path, capsys):
    (tmp_path / 'needs').mkdir()
    (tmp_path / 'needs' / 'n.toml').write_text(NEED, encoding='utf-8')
    assert conflicts.main([str(tmp_path)]) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith('1 claims, 0 findings')


def test_main_no_fail_always_exits_0(tmp_path, capsys):
    project = make_project(tmp_path)
    assert conflicts.main([str(project), '--no-fail']) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith('6 claims, 3 findings')
    # the event is still recorded with --no-fail
    assert len((project / 'events.jsonl').read_text(encoding='utf-8').splitlines()) == 1


def test_event_time_is_utc(tmp_path):
    event = conflicts.run(make_project(tmp_path))
    assert event['time_utc'].endswith(('+00:00', 'Z'))


def test_a_missing_project_folder_fails_and_writes_nothing(tmp_path, capsys):
    missing = tmp_path / 'no' / 'such' / 'project'
    assert conflicts.main([str(missing)]) == 2
    assert 'not found' in capsys.readouterr().err
    assert not (tmp_path / 'no').exists()
