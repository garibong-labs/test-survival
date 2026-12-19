from types import SimpleNamespace
import hashlib

import pytest

from test_survival.adapters.java_maven import JavaMavenAdapter
from test_survival.config import validate
from test_survival.io import atomic_text, read_csv, read_json, write_csv, write_json
from test_survival.stages import population
from test_survival.stages.generated_exclusions import apply_exclusions


def fixture(exp, *, ktester=False, selectors=()):
    group = dict(name='g', rounds={'max':4}, method='ktester' if ktester else 'ouedraogo',
                 impl='author-tool' if ktester else 'native', **({'tool_path':'/unused'} if ktester else {}))
    config = validate(dict(name='test', project={'repo':'/unused'}, anchor='t', generators=[group],
                           population={'exclude':{'g':list(selectors)}}))
    group = config['generators'][0]
    write_csv(exp/'dev/dev-denominator.csv', [], ['class', 'method', 'kind'])
    rows = []
    # B repeats A's body. D fails at t, but nothing runs before survive, so it is counted.
    for number, (name, body) in enumerate([('A', 'same'), ('B', 'same'), ('C', 'other'), ('D', 'failed')]):
        directory = exp/'generated/g'/f'round{number+1}'
        source = directory/('project/test_classes' if ktester else 'sources')/(name+'.java')
        atomic_text(source, 'package p;\nclass '+name+' {\n  @Test void works() { '+body+'(); }\n}\n')
        file = str(source.relative_to(exp))
        rows.append(dict(file=file, **{'class':'p.'+name}, method='works', kind='plain',
                         body_hash=hashlib.sha256((body+'();').encode()).hexdigest(), id=file+'|p.'+name+'|works',
                         round=directory.name, technique='KTester' if ktester else 'ZSL', counted_by='parse'))
    return config, group, rows


@pytest.mark.parametrize('selector', ['p.A', 'p.A#works', 'generated/g/round1/sources/A.java'])
def test_counting_filters_after_cross_round_dedup_and_audits(tmp_path, selector):
    config, _, rows = fixture(tmp_path, selectors=[selector, 'p.Missing'])
    population.freeze(tmp_path, config)
    frozen = read_json(tmp_path/'results/frozen-denominators.json')['g']
    assert [t['class'] for t in frozen] == ['p.C', 'p.D']  # B is not promoted after excluding A.
    audit = read_csv(tmp_path/'results/generated-exclusions.csv')
    assert audit == [dict(group='g', file=rows[0]['file'], **{'class':'p.A'}, method='works',
                          selector=selector, counted_by='parse', prior_admission='yes',
                          reason='excluded-by-configuration')]
    summary = read_json(tmp_path/'results/generated-exclusions.json')['g']
    assert (summary['before'], summary['excluded'], summary['after'], summary['unmatched']) == (3, 1, 2, ['p.Missing'])
    for n, final in [(1, 0), (2, 0), (3, 1), (4, 2)]:
        funnel = read_json(tmp_path/f'generated/g/round{n}/funnel.json')
        assert funnel['final_kept'] == final and funnel['configured_excluded_total'] == 1
    population.freeze(tmp_path, config)
    assert read_csv(tmp_path/'results/generated-exclusions.csv') == audit
    config['population']['exclude'] = {}
    population.freeze(tmp_path, config)
    assert [t['class'] for t in read_json(tmp_path/'results/frozen-denominators.json')['g']] == ['p.A', 'p.C', 'p.D']
    assert read_csv(tmp_path/'results/generated-exclusions.csv') == []


def test_ktester_alias_and_method_selector_keep_sibling(tmp_path):
    config, group, rows = fixture(tmp_path, ktester=True, selectors=['generated/g/round1/sources/A.java'])
    assert apply_exclusions(tmp_path, config, group, rows[:1]) == []
    sibling = dict(rows[0], method='other', id='other')
    config['population']['exclude'] = {'g':['p.A#works']}
    assert apply_exclusions(tmp_path, config, group, [rows[0], sibling]) == [sibling]
    config['population']['exclude'] = {'g':['generated/g/round1/other/test_classes/A.java']}
    assert apply_exclusions(tmp_path, config, group, rows[:1]) == rows[:1]


def test_audit_discloses_counted_but_not_admitted_candidates(tmp_path):
    config, group, rows = fixture(tmp_path, selectors=['p.B'])
    population.freeze(tmp_path, config)
    audit = read_csv(tmp_path/'results/generated-exclusions.csv')
    # B was a duplicate of A, so the selector removed nothing that was admitted.
    assert audit[0]['class'] == 'p.B' and audit[0]['prior_admission'] == 'no'
    assert read_json(tmp_path/'results/generated-exclusions.json')['g']['excluded'] == 0


@pytest.mark.parametrize('cached', [True, False])
def test_generated_policy_pool_counts_then_filters(tmp_path, monkeypatch, cached):
    from test_survival.policy import pools
    pool_exp = tmp_path/'results/policy/pools/g/2'
    config, group, rows = fixture(pool_exp, selectors=['p.A'])
    if cached:
        for directory in sorted((pool_exp/'generated/g').glob('round*')):
            population.count_round(pool_exp, config, group, directory)
    scope = [dict(file='src/main/java/Production.java', **{'class':'p.Production'})]
    for row in rows:
        write_json(pool_exp/'generated/g'/row['round']/'generation.json',
                   [dict(file=row['file'], target_class='p.Production')])
    b = SimpleNamespace(exp=tmp_path, execution_config=config, scope={'classes':scope},
                        by_index={2:{'date':'2026-01-01'}})
    write_json(tmp_path/'state/run.json', dict(status='running', run_id='fixture'))
    monkeypatch.setattr(JavaMavenAdapter, 'build', lambda *a: {'build':'ok'})
    monkeypatch.setattr(JavaMavenAdapter, 'setup_runner', lambda *a: None)
    monkeypatch.setattr(JavaMavenAdapter, 'list_production_methods',
                        lambda *a: dict(classes={'p.Production':{}}, methods=[]))
    monkeypatch.setattr(JavaMavenAdapter, 'list_test_methods', lambda *a: {'methods':[]})
    monkeypatch.setattr(JavaMavenAdapter, 'worker', lambda *a: pytest.fail('Counting runs no test'))
    calls = []
    original = population.Counter.count
    monkeypatch.setattr(population.Counter, 'count', lambda self, *a: calls.append(1) or original(self, *a))
    monkeypatch.setattr(pools, 'generate', lambda *a, **kw:pytest.fail('No model calls'))
    pool = pools.build_pool(b, dict(group='g', index=2, sha='sha'), 0)
    assert [t['class'] for t in pool] == ['p.C', 'p.D']
    assert read_csv(pool_exp/'results/generated-exclusions.csv')[0]['class'] == 'p.A'
    assert read_json(pool_exp/'funnel.json')[-1]['final_kept'] == 2
    assert len(calls) == (0 if cached else 4)


def test_report_discloses_exclusions_and_unmatched_selectors(tmp_path, monkeypatch):
    from test_survival.stages import report
    config, _, _ = fixture(tmp_path, selectors=['p.A', 'p.Missing'])
    population.freeze(tmp_path, config)
    write_csv(tmp_path/'results/survival.csv', [dict(index=0, dev_alive=0, g_alive=1)],
              ['index', 'dev_alive', 'g_alive'])
    write_json(tmp_path/'results/survival-consistency.json',
               dict(missing_records=[], transition_identity=True, alive_within_denominator=True, never_failed_at_most_alive=True, never_failed_nonincreasing=True, raw_count_matches=True))
    write_json(tmp_path/'results/coverage-consistency.json',
               dict(identical_executable_line_sets=[], coverage_indices=[], missing=[]))
    monkeypatch.setattr(report.tables, 'build', lambda *a: None)
    monkeypatch.setattr(report.figures, 'build', lambda *a: None)
    monkeypatch.setattr(report.figures, 'png', lambda *a: False)
    from test_survival.generators import completion
    monkeypatch.setattr(completion, 'record', lambda *a: None)
    report.run(tmp_path, config)
    summary = read_json(tmp_path/'results/final-summary.json')
    assert summary['generated_exclusions']['g']['excluded'] == 1
    for path in ['README.md', 'results/consistency.md']:
        text = (tmp_path/path).read_text()
        assert 'population.exclude removed 1 of 3' in text
        assert 'unmatched population.exclude selectors: p.Missing' in text
