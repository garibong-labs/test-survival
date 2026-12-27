"""Coverage, outcome and per-test outputs of the per-commit rule (batch execution)."""
from copy import deepcopy

import pytest

from test_batch_baseline import fixture, setup_worker
from test_survival.adapters.java_maven import JavaMavenAdapter
from test_survival.io import read_csv, read_json, resolve_path, write_csv, write_json
from test_survival.report import per_test, tables
from test_survival.stages import cover, survive

A = 'src/main/java/A.java'
# `a` covers line 1 and `b` line 2 of the two changed lines; `c` (group o) covers none.
# Evaluated indices are 2, 4 and 6: `a` fails at 2, does not compile at 4, passes at 6.
STATES = {(2,'a'):'fail', (4,'a'):'compile-fail'}


def measured(tmp_path, monkeypatch, states=STATES):
    config = fixture(tmp_path); config['runner']['workers']['survive'] = 1
    jobs = []; setup_worker(monkeypatch, jobs)
    def worker(self, job):
        jobs.append(deepcopy(job))
        methods = []
        for t in job['methods']:
            state = states.get((job['index'], t['method']), 'pass')
            lines = [] if state == 'compile-fail' or t['method'] == 'c' else [[A, 1 if t['method'] == 'a' else 2]]
            methods.append(dict(t, state=state, message='', lines=lines))
        return dict(index=job['index'], sha=job['sha'], status='evaluated', coverage_version=3, coverage_status='complete',
                    coverage_reason='', universe=[[A,1],[A,2]], files=[], compile=[], runs=[], methods=methods)
    monkeypatch.setattr(JavaMavenAdapter, 'worker', worker)
    survive.run(tmp_path, config); cover.run(tmp_path, config)
    return config, jobs


def test_coverage_unions_every_executed_method_and_reports_the_passing_only_value(tmp_path, monkeypatch):
    config, jobs = measured(tmp_path, monkeypatch)
    assert all(sorted(t['method'] for t in j['methods']) == ['a','b','c'] for j in jobs)
    coverage = {int(r['index']):r for r in read_csv(tmp_path/'results/changed-lines.csv')}
    value = lambda index, name: coverage[index][name]
    assert [value(i,'scope_executable') for i in (2,4,6)] == ['2','2','2']
    # Index 2: the failing `a` executed line 1. Index 4: `a` did not compile, so it
    # contributes nothing, and the index is not reported as missing coverage.
    assert [value(i,'scope_dev_covered') for i in (2,4,6)] == ['2','1','2']
    assert [value(i,'scope_dev_covered_passing') for i in (2,4,6)] == ['1','1','2']
    assert [value(i,'scope_dev_percent') for i in (2,4,6)] == ['100.0','50.0','100.0']
    assert [value(i,'scope_o_covered') for i in (2,4,6)] == ['0','0','0']
    assert [value(i,'dev_broken') for i in (2,4,6)] == ['1','0','0']
    assert value(5,'scope_dev_covered') == ''  # build failure: not evaluated
    assert {m['index'] for m in read_json(tmp_path/'results/coverage-consistency.json')['missing']} == {5}
    lines = {int(r['line']):r for r in read_csv(tmp_path/'results/coverage/2-dev-lines.csv')}
    assert (lines[1]['covered'], lines[1]['covered_passing']) == ('yes', 'no')
    assert (lines[2]['covered'], lines[2]['covered_passing']) == ('yes', 'yes')
    assert not (tmp_path/'results/alive-entering.json').exists()


def test_survival_outcomes_and_tables(tmp_path, monkeypatch):
    config, _ = measured(tmp_path, monkeypatch)
    curves = read_csv(tmp_path/'results/survival.csv')
    assert [r['dev_alive'] for r in curves] == ['2','2','1','1','1','1','2']
    assert [r['dev_never_failed'] for r in curves] == ['2','2','1','1','1','1','1']
    for previous, row in zip(curves, curves[1:]):
        for g in ('dev','child','o'):
            assert int(row[g+'_alive']) == int(previous[g+'_alive'])-int(row[g+'_broken'])+int(row[g+'_recovered'])
    changes = [(r['index'], r['id'].rsplit('|',1)[-1], r['change'], r['state']) for r in read_csv(tmp_path/'results/state-changes.csv')]
    assert changes == [('2','a','broke','fail'), ('6','a','recovered','pass')]
    outcomes = {(r['group'], r['id'].rsplit('|',1)[-1]):r for r in read_csv(tmp_path/'results/test-outcomes.csv')}
    assert {k:(r['outcome'], r['broken_commits'], r['first_broken_index'], r['last_state']) for k,r in outcomes.items()} == {
        ('dev','a'):('recovered','2','2','pass'), ('dev','b'):('always-pass','0','','pass'),
        ('child','b'):('always-pass','0','','pass'), ('o','c'):('always-pass','0','','pass')}
    tables.build(tmp_path, config)
    table1 = (tmp_path/'results/table1-survival-by-event.md').read_text()
    assert all(f'| {i} |' in table1 for i in (0,2,6)) and '| 4 |' not in table1  # t, last, and where a count changed
    table2 = (tmp_path/'results/table2-breaking-commits.md').read_text()
    assert 'recover' in table2.lower() and '| 2 |' in table2 and '| 6 |' in table2 and '| 4 |' not in table2
    table5 = (tmp_path/'results/table5-test-outcomes.md').read_text()
    row = next(line for line in table5.splitlines() if line.startswith('| Dev |') or line.startswith('| dev |'))
    assert [c.strip() for c in row.split('|')[2:-1]] == ['2', '1 (50.0%)', '1 (50.0%)', '0 (0.0%)', '0', '0', '0', '2', '2', '2']
    assert not (tmp_path/'results/first-failures.csv').exists()


def test_a_method_not_passing_at_t_is_in_the_table_at_t_and_in_no_later_table(tmp_path, monkeypatch):
    """`b` fails at t and passes at every later commit, where it executes line 2.
    Dev is `a` from t on (child, which is `b` alone, is empty): `b` is not in a
    survival count, and line 2 is not a line of Dev or of a per-test row."""
    config, jobs = measured(tmp_path, monkeypatch, {**STATES, (0,'b'):'fail'})
    assert all(sorted(t['method'] for t in j['methods']) == ['a','b','c'] for j in jobs)  # every frozen method still runs
    assert [m['state'] for m in read_json(tmp_path/'results/raw/6-dev.json')['methods']] == ['pass', 'pass']
    curves = read_csv(tmp_path/'results/survival.csv')
    assert [r['dev_alive'] for r in curves] == ['1','1','0','0','0','0','1']
    assert {r['child_alive'] for r in curves} == {'0'}
    coverage = {int(r['index']):r for r in read_csv(tmp_path/'results/changed-lines.csv')}
    assert [coverage[i]['scope_dev_covered'] for i in (2,4,6)] == ['1','0','1']
    assert [coverage[i]['scope_dev_covered_passing'] for i in (2,4,6)] == ['0','0','1']
    assert [coverage[i]['scope_child_covered'] for i in (2,4,6)] == ['0','0','0']
    pairs = read_csv(tmp_path/'results/per-test-changed-lines.csv')
    assert sorted((int(r['index']), r['group'], r['id'].rsplit('|',1)[-1]) for r in pairs if r['group'] != 'o') == [(2,'dev','a'), (6,'dev','a')]
    tests = read_csv(tmp_path/'results/per-test-changed-lines-tests.csv')
    assert sorted((r['group'], r['id'].rsplit('|',1)[-1]) for r in tests) == [('dev','a'), ('o','c')]
    tables.build(tmp_path, config)
    at_t = (tmp_path/'results/tests-at-t.md').read_text().splitlines()
    assert at_t[4] == '| Group | Methods | Passing at t | Not passing at t | absent | compile-fail | error | fail | timeout |'
    cells = {line.split('|')[1].strip().lower():[c.strip() for c in line.split('|')[2:-1]] for line in at_t[6:]}
    assert cells['dev'] == ['2', '1 (50.0%)', '1 (50.0%)', '0', '0', '0', '1', '0']
    assert cells['child'] == ['1', '0 (0.0%)', '1 (100.0%)', '0', '0', '0', '1', '0']
    assert cells['o'] == ['1', '1 (100.0%)', '0 (0.0%)', '0', '0', '0', '0', '0']
    table1 = (tmp_path/'results/table1-survival-by-event.md').read_text()
    assert '| 1 (100.0%) | 0 (n/a) | 1 (100.0%) |' in table1  # row 0: the methods passing at t are the denominator
    table5 = (tmp_path/'results/table5-test-outcomes.md').read_text()
    row = next(line for line in table5.splitlines() if line.lower().startswith('| dev |'))
    assert [c.strip() for c in row.split('|')[2:6]] == ['1', '0 (0.0%)', '1 (100.0%)', '0 (0.0%)']


def test_per_test_files_leave_out_a_row_without_lines(tmp_path, monkeypatch):
    # A JavaScript test of a file that timed out or crashed has no recorded lines:
    # what it executed is unknown, which is not a measured zero.
    config, _ = measured(tmp_path, monkeypatch)
    path = next((tmp_path/'results/raw').glob('2-o.json*'))
    raw = read_json(path)
    (row,) = raw['methods']
    row['state'] = 'timeout'; del row['lines']
    write_json(path.with_name('2-o.json'), raw, compress=path.suffix == '.gz')
    changes = read_csv(tmp_path/'results/state-changes.csv')
    changes.append(dict(changes[0], group='o', id=row['id'], index='2', state='timeout', change='broke'))
    write_csv(tmp_path/'results/state-changes.csv', changes, list(changes[0]))
    per_test.build(tmp_path, config)
    assert not [r for r in read_csv(tmp_path/'results/per-test-changed-lines.csv') if (r['index'], r['group']) == ('2','o')]
    commits = {(int(r['index']), r['group']):r for r in read_csv(tmp_path/'results/per-test-changed-lines-commits.csv')}
    assert (commits[2,'o']['executed'], commits[4,'o']['executed']) == ('0','1')
    (test,) = [r for r in read_csv(tmp_path/'results/per-test-changed-lines-tests.csv') if r['group'] == 'o']
    assert (test['commits_executed'], test['broke_touching'], test['broke_not_touching'], test['broke_unmeasured']) == ('2','0','0','1')


def test_per_test_files_agree_with_changed_lines(tmp_path, monkeypatch):
    config, jobs = measured(tmp_path, monkeypatch)
    count = len(jobs)
    pairs = read_csv(tmp_path/'results/per-test-changed-lines.csv')
    assert not (tmp_path/'results/per-test-changed-lines.csv').exists()  # written compressed
    assert (tmp_path/'results/per-test-changed-lines.csv.gz').exists()
    short = lambda r: (int(r['index']), r['group'], r['id'].rsplit('|',1)[-1])
    by_pair = {short(r):r for r in pairs}
    # One pair per method that ran, passing or failing; the compile failure at index 4 forms none.
    assert sorted(k for k in by_pair if k[1] == 'dev') == [(2,'dev','a'),(2,'dev','b'),(4,'dev','b'),(6,'dev','a'),(6,'dev','b')]
    assert (by_pair[2,'dev','a']['state'], by_pair[2,'dev','a']['covered'], by_pair[2,'dev','a']['executable']) == ('fail','1','2')
    assert all(r['covered'] == '0' for k,r in by_pair.items() if k[1] == 'o')
    commits = {(int(r['index']), r['group']):r for r in read_csv(tmp_path/'results/per-test-changed-lines-commits.csv')}
    changed = {int(r['index']):r for r in read_csv(tmp_path/'results/changed-lines.csv')}
    assert sorted({i for i,_ in commits}) == [2,4,6]
    for (index, group), row in commits.items():
        assert row['union_covered'] == changed[index][f'scope_{group}_covered']
        assert row['executable'] == changed[index]['scope_executable']
    assert {k:(r['executed'], r['touching'], r['max_covered'], r['median_covered_touching'], r['sum_covered']) for k,r in commits.items() if k[1] == 'dev'} == {
        (2,'dev'):('2','2','1','1','2'), (4,'dev'):('1','1','1','1','1'), (6,'dev'):('2','2','1','1','2')}
    assert commits[4,'o']['touching'] == '0' and commits[4,'o']['median_covered_touching'] == ''
    tests = {(r['group'], r['id'].rsplit('|',1)[-1]):r for r in read_csv(tmp_path/'results/per-test-changed-lines-tests.csv')}
    assert {k:(r['commits_executed'], r['commits_touching'], r['mean_fraction'], r['outcome'], r['broke_touching'], r['broke_not_touching'], r['broke_unmeasured'])
            for k,r in tests.items()} == {
        ('dev','a'):('2','2','0.5','recovered','1','0','0'), ('dev','b'):('3','3','0.5','always-pass','0','0','0'),
        ('child','b'):('3','3','0.5','always-pass','0','0','0'), ('o','c'):('3','0','0.0','always-pass','0','0','0')}
    values = per_test.summary(tmp_path, config)
    assert values['dev'] == dict(executable=6, union_covered=5, indices=3, pairs=5, touching_pairs=5, mean_fraction=0.5,
                                 mean_fraction_touching=0.5, mean_best_single=0.5, never_touching=0, no_pairs=0, methods=2)
    assert values['o']['never_touching'] == 1 and values['o']['mean_fraction_touching'] is None
    tables.build(tmp_path, config)
    table6 = (tmp_path/'results/table6-per-test-changed-line-coverage.md').read_text()
    assert '5 / 6 (83.33%)' in table6 and 'pair-weighted' in table6
    # Passing-only totals sit beside the totals, whose keys are group names.
    consistency = read_json(tmp_path/'results/coverage-consistency.json')
    assert consistency['totals_passing_only']['scope'] == {'dev':4, 'child':3, 'o':0}
    assert set(consistency['totals']['scope']) == {'executable','dev','child','o'}
    assert consistency['totals_broken_in_listed_commits']['scope'] == {'dev':1, 'child':0, 'o':0}
    # Building the files reads recorded lines only.
    assert per_test.build(tmp_path, config) == len(pairs) and len(jobs) == count
    # A disagreement with changed-lines.csv is an error, never a silent difference.
    rows = read_csv(tmp_path/'results/changed-lines.csv'); assert rows[0]['index'] == '2'; rows[0]['scope_dev_covered'] = '1'
    write_csv(tmp_path/'results/changed-lines.csv', rows, list(rows[0]))
    with pytest.raises(RuntimeError, match='Per-test union differs from changed-lines.csv at index 2 for dev'):
        per_test.build(tmp_path, config)


def test_pairs_are_written_as_a_stream_and_published_only_when_the_checks_pass(tmp_path, monkeypatch):
    """The pair grid is never held as a list; a failed check keeps the published file."""
    config, _ = measured(tmp_path, monkeypatch)
    published = tmp_path/'results/per-test-changed-lines.csv.gz'
    before = published.read_bytes(); rows = read_csv(tmp_path/'results/per-test-changed-lines.csv')
    written = []
    original = per_test.csv.DictWriter.writerow
    monkeypatch.setattr(per_test.csv.DictWriter, 'writerow', lambda self, row: (written.append(row['id']), original(self, row))[1])
    monkeypatch.setattr(per_test, 'write_csv', lambda path, data, fields, **options: written.append(path.name))
    assert per_test.build(tmp_path, config) == len(rows)
    # One row at a time through the stream; the two summaries follow the last pair.
    assert written[0] == 'id' and written[1:-2] == [r['id'] for r in rows] and written[-2:] == list(per_test.FILES[1:])
    assert published.read_bytes() == before  # equal pairs give equal bytes
    monkeypatch.undo(); measured_rows = read_csv(tmp_path/'results/changed-lines.csv')
    measured_rows[-1]['scope_dev_covered'] = '0'
    write_csv(tmp_path/'results/changed-lines.csv', measured_rows, list(measured_rows[0]))
    with pytest.raises(RuntimeError, match='Per-test union differs'):
        per_test.build(tmp_path, config)
    assert published.read_bytes() == before and not list((tmp_path/'results').glob('*.tmp'))


def test_a_repaired_row_judged_not_to_have_run_contributes_no_line_anywhere(tmp_path, monkeypatch):
    """A coverage repair keeps the verdict and may bring lines from a retry that
    ran. The group union and the per-test rows apply the same rule to it."""
    config, _ = measured(tmp_path, monkeypatch)
    path = tmp_path/'results/raw/4-dev.json'; raw = read_json(path)
    row = next(t for t in raw['methods'] if t['method'] == 'a')
    assert row['state'] == 'compile-fail'
    row.update(lines=[[A,1]], remeasured_state='pass')
    resolve_path(path).unlink(); write_json(path, raw, compress=True)
    cover.run(tmp_path, config)  # would stop with "Per-test union differs" under two rules
    changed = {int(r['index']):r for r in read_csv(tmp_path/'results/changed-lines.csv')}
    assert (changed[4]['scope_dev_covered'], changed[4]['scope_dev_covered_passing']) == ('1','1')
    commits = {(int(r['index']), r['group']):r for r in read_csv(tmp_path/'results/per-test-changed-lines-commits.csv')}
    assert (commits[4,'dev']['union_covered'], commits[4,'dev']['executed']) == ('1','1')


def test_a_break_without_coverage_is_unmeasured_not_non_touching(tmp_path, monkeypatch):
    config, _ = measured(tmp_path, monkeypatch)
    counts = lambda: {(r['group'], r['id'].rsplit('|',1)[-1]):(r['broke_touching'], r['broke_not_touching'], r['broke_unmeasured'])
                      for r in read_csv(tmp_path/'results/per-test-changed-lines-tests.csv')}
    assert counts()['dev','a'] == ('1','0','0')
    # The group's coverage is missing at index 2, where `a` broke by failing.
    rows = read_csv(tmp_path/'results/changed-lines.csv')
    for name in ('scope_dev_covered','scope_dev_percent','scope_dev_covered_passing'): rows[0][name] = ''
    write_csv(tmp_path/'results/changed-lines.csv', rows, list(rows[0]))
    per_test.build(tmp_path, config)
    assert counts()['dev','a'] == ('0','0','1')
    # A method that did not compile executed no line, whatever the coverage says.
    changes = read_csv(tmp_path/'results/state-changes.csv'); changes[0]['state'] = 'compile-fail'
    write_csv(tmp_path/'results/state-changes.csv', changes, list(changes[0]))
    per_test.build(tmp_path, config)
    assert counts()['dev','a'] == ('0','1','0')


def test_methods_without_a_measured_pair_are_not_reported_as_never_touching(tmp_path, monkeypatch):
    """Coverage of group `o` is unavailable at every changed commit: nothing is known about `c`."""
    config, _ = measured(tmp_path, monkeypatch)
    rows = read_csv(tmp_path/'results/changed-lines.csv')
    for row in rows:
        if row['scope_executable'] not in ('', '0'):
            row['scope_o_covered'] = row['scope_o_covered_passing'] = ''
    write_csv(tmp_path/'results/changed-lines.csv', rows, list(rows[0]))
    per_test.build(tmp_path, config)
    values = per_test.summary(tmp_path, config)
    assert (values['o']['pairs'], values['o']['never_touching'], values['o']['no_pairs'], values['o']['methods']) == (0, 0, 1, 1)
    assert (values['dev']['never_touching'], values['dev']['no_pairs']) == (0, 0)
    tables.per_test_table(tmp_path, config, ['dev','child','o'], {g:g for g in ('dev','child','o')})
    table = (tmp_path/'results/table6-per-test-changed-line-coverage.md').read_text()
    assert 'Methods with pairs, none touching | Methods without a pair' in table
    assert [line for line in table.splitlines() if line.startswith('| o |')][0].endswith('| 0 / 1 | 1 / 1 |')


def test_disabled_changed_line_coverage_writes_no_per_test_files(tmp_path, monkeypatch):
    config, _ = measured(tmp_path, monkeypatch)
    config['coverage']['changed_line'] = False
    assert per_test.build(tmp_path, config) is None
    assert not list((tmp_path/'results').glob('per-test-changed-lines*'))


def test_legacy_passing_only_coverage_is_unavailable_for_a_map_without_lines(tmp_path, monkeypatch):
    """A legacy line map holds no passing-only column. Without any executable
    line it has no row to show that, and the value must not become a measured 0."""
    config, _ = measured(tmp_path, monkeypatch)
    for group in ('dev','child','o'):
        path = tmp_path/f'results/coverage/4-{group}-lines.csv'
        resolve_path(path).unlink(); write_csv(path, [], ['file','line','covered'])
    cover.aggregate(tmp_path, config)
    row = {int(r['index']):r for r in read_csv(tmp_path/'results/changed-lines.csv')}[4]
    assert (row['scope_executable'], row['scope_dev_covered'], row['scope_dev_covered_passing']) == ('0','0','0')  # batch measures it
    config['survival']['execution'] = 'legacy'
    cover.aggregate(tmp_path, config)
    row = {int(r['index']):r for r in read_csv(tmp_path/'results/changed-lines.csv')}[4]
    assert (row['scope_executable'], row['scope_dev_covered'], row['scope_dev_covered_passing']) == ('0','0','')


def test_legacy_passing_only_totals_stay_unavailable_without_a_listed_commit(tmp_path, monkeypatch):
    """With no commit to list there is nothing to sum, which is not a measured 0."""
    config, _ = measured(tmp_path, monkeypatch)
    groups = ('dev','child','o')
    row = dict(index=2, sha='2', subject='change', **{f'{c}_executable':0 for c in ('all','scope','other')},
               **{f'{c}_{g}_covered{suffix}':value for c in ('all','scope','other') for g in groups for suffix,value in (('',0),('_passing',''))},
               **{f'{g}_broken':0 for g in groups}, **{f'{g}_pre_image_covered':'' for g in groups})
    write_csv(tmp_path/'results/changed-lines.csv', [row], list(row))
    config['survival']['execution'] = 'legacy'
    tables.build(tmp_path, config)
    consistency = read_json(tmp_path/'results/coverage-consistency.json')
    for category in ('all','scope','other'):
        assert consistency['totals'][category] == dict(executable=0, dev=0, child=0, o=0)
        assert consistency['totals_passing_only'][category] == dict(dev=None, child=None, o=None)
    table3 = (tmp_path/'results/table3-changed-line-coverage.md').read_text()
    assert table3.count('| Total | Common measured commits | 0 |') == 3 and table3.count('unavailable | unavailable | unavailable') == 3
    # Batch execution measured the lines: no listed commit is a total of 0 there.
    config['survival']['execution'] = 'batch'
    tables.build(tmp_path, config)
    assert read_json(tmp_path/'results/coverage-consistency.json')['totals_passing_only']['scope'] == dict(dev=0, child=0, o=0)


def test_legacy_execution_writes_no_per_test_files(tmp_path, monkeypatch):
    config, _ = measured(tmp_path, monkeypatch)
    assert (tmp_path/'results/per-test-changed-lines-tests.csv').exists()
    config['survival']['execution'] = 'legacy'
    assert per_test.build(tmp_path, config) is None
    assert not list((tmp_path/'results').glob('per-test-changed-lines*'))
    assert per_test.summary(tmp_path, config) is None
