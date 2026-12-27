"""Every method is executed and judged at every evaluated commit."""
from contextlib import nullcontext
from copy import deepcopy

import pytest

from test_policy import baseline, test_test
from test_survival.adapters.java_maven import JavaMavenAdapter
from test_survival.adapters.run_reuse import PRE_BOUNDED_COVERAGE, survival_provenance_matches
from test_survival.config import validate
from test_survival.io import read_csv, read_json, write_csv, write_json
from test_survival.policy.baseline import Baseline
from test_survival.policy.config import reusable_run
from test_survival.policy.pipeline import Steps
from test_survival.policy.plan import build_plan
from test_survival.policy.segments import execution_id, key
from test_survival.stages import survive


def legacy_fixture(tmp_path, states, *, skip='main-sources'):
    """Three methods over seven commits: index 2 untouched, index 3 fails to build."""
    config = validate(dict(name='per-commit', anchor='t', project={'repo':str(tmp_path)},
                           range={'skip_untouched':skip},
                           dev={'groups':[{'name':'dev'}, {'name':'scope', 'derive_from':'dev'}]}))
    config['runner']['workers']['survive']=1
    methods = [dict(id=n, file='T.java', execution_hash='source', **{'class':'T'}, method=n, kind='plain') for n in 'abc']
    frozen = {'dev':methods, 'scope':methods[1:]}
    write_json(tmp_path/'results/frozen-denominators.json', frozen)
    write_json(tmp_path/'results/anchor.json', dict(sha='anchor', date='date'))
    commits = [dict(index=i, sha=str(i), date='date', subject='change',
                    **{'changes-src-main':'no' if i==2 else 'yes'}) for i in range(1,8)]
    write_csv(tmp_path/'results/commits.csv', commits, list(commits[0]))
    write_json(tmp_path/'results/commit-paths.json', {str(i):['README.md' if i==2 else 'src/main/java/A.java'] for i in range(1,8)})
    for i in range(1,8):
        write_json(tmp_path/f'results/builds/{i}.json', dict(sha=str(i), build='fail' if i==3 else 'ok'))
    def observe(index, selected):
        return [dict(t, state=states.get((index,t['id']), 'pass'), flaky=False, message='fixture') for t in selected]
    return config, frozen, commits, observe


@pytest.mark.parametrize('held', [[], ['a']])
def test_baseline_measures_again_a_record_missing_a_requested_method(tmp_path, monkeypatch, held):
    """The fingerprint matches and no row is a cumulative-rule marker, but the
    record does not hold the requested methods: it is measured, not returned."""
    config, frozen, commits, observe = legacy_fixture(tmp_path, {}, skip='none')
    adapter = JavaMavenAdapter(tmp_path, config)
    fingerprint = adapter.run_fingerprint(frozen['dev'])
    write_json(tmp_path/'results/raw/1-dev.json',
               dict(index=1, sha='1', group='dev', status='evaluated', files=[], input_sha256=fingerprint,
                    runner_sha256=adapter.provenance(), methods=observe(1, [t for t in frozen['dev'] if t['id'] in held])))
    calls=[]
    monkeypatch.setattr(survive, 'measurement_session', lambda *a: nullcontext())
    def worker(self, job):
        calls.append(job['index'])
        record=dict(index=job['index'], sha=job['sha'], group=job['group'], status='evaluated', files=[],
                    input_sha256=job['input_sha256'], runner_sha256=job['runner_sha256'],
                    methods=observe(job['index'], job['methods']))
        write_json(self.exp/job['output'], record)
        return record
    monkeypatch.setattr(JavaMavenAdapter, 'worker', worker)
    survive.run(tmp_path, config)
    assert 1 in calls  # index 0, the anchor t, is measured first
    assert [t['id'] for t in read_json(tmp_path/'results/raw/1-dev.json')['methods']]==['a','b','c']


def test_baseline_requests_every_method_at_every_evaluated_commit(tmp_path, monkeypatch):
    # a fails once and recovers, b stays broken from index 4, c is absent once and recovers.
    states = {(1,'a'):'fail', (4,'b'):'fail', (5,'b'):'compile-fail', (6,'b'):'fail', (7,'b'):'fail', (6,'c'):'absent'}
    config, frozen, commits, observe = legacy_fixture(tmp_path, states)
    adapter = JavaMavenAdapter(tmp_path, config)
    fingerprint = adapter.run_fingerprint(frozen['dev'])
    old_provenance = {**adapter.provenance(), **PRE_BOUNDED_COVERAGE}
    for row in commits:
        i=row['index']
        if i==3 or i>3:
            continue
        for group in frozen:
            raw = dict(index=i, sha=str(i), group=group, status='skipped-untouched' if i==2 else 'evaluated',
                       methods=observe(i, frozen[group]), files=[], input_sha256=fingerprint, runner_sha256=old_provenance)
            write_json(tmp_path/f'results/{"raw" if group=="dev" else "raw-derived"}/{i}-{group}.json', raw)
    cached = tmp_path/'results/raw/1-dev.json'; cached_bytes=cached.read_bytes()
    calls=[]
    monkeypatch.setattr(survive, 'measurement_session', lambda *a: nullcontext())
    def worker(self, job):
        calls.append(deepcopy(job))
        record=dict(index=job['index'], sha=job['sha'], group=job['group'], status='evaluated', files=[],
                    input_sha256=job['input_sha256'], runner_sha256=job['runner_sha256'],
                    methods=observe(job['index'], job['methods']))
        write_json(self.exp/job['output'], record)
        return record
    monkeypatch.setattr(JavaMavenAdapter, 'worker', worker)
    survive.run(tmp_path, config)
    # A method that failed earlier is requested again; nothing is skipped as dead.
    assert [(j['index'], [t['id'] for t in j['methods']]) for j in calls] == [(i,['a','b','c']) for i in (0,4,5,6,7)]
    assert all('dead_methods' not in j and j['input_sha256']==fingerprint for j in calls)
    assert cached.read_bytes() == cached_bytes
    curves = read_csv(tmp_path/'results/survival.csv')
    column = lambda name: [int(r[name]) for r in curves]
    assert [r['evaluated'] for r in curves] == ['yes','yes','no','no','yes','yes','yes','yes']
    assert column('dev_alive') == [3,2,2,2,2,2,1,2]          # a recovers at 4, c at 7
    assert column('dev_broken') == [0,1,0,0,1,0,1,0]
    assert column('dev_recovered') == [0,0,0,0,1,0,0,1]
    assert column('dev_never_failed') == [3,2,2,2,1,1,0,0]   # the removed cumulative curve
    assert column('scope_alive') == [2,2,2,2,1,1,0,1]
    for g in ('dev','scope'):
        for previous, row in zip(curves, curves[1:]):
            assert int(row[g+'_alive']) == int(previous[g+'_alive'])-int(row[g+'_broken'])+int(row[g+'_recovered'])
    changes = [(r['index'],r['group'],r['id'],r['change'],r['state']) for r in read_csv(tmp_path/'results/state-changes.csv') if r['group']=='dev']
    assert changes == [('1','dev','a','broke','fail'), ('4','dev','b','broke','fail'), ('4','dev','a','recovered','pass'),
                       ('6','dev','c','broke','absent'), ('7','dev','c','recovered','pass')]
    outcomes = {r['id']:r for r in read_csv(tmp_path/'results/test-outcomes.csv') if r['group']=='dev'}
    assert {k:(r['outcome'],r['broken_commits'],r['first_broken_index'],r['last_state']) for k,r in outcomes.items()} == {
        'a':('recovered','1','1','pass'), 'b':('broken-at-end','4','4','fail'), 'c':('recovered','1','6','pass')}
    consistency = read_json(tmp_path/'results/survival-consistency.json')
    assert all(consistency[k] for k in ('transition_identity','alive_within_denominator','never_failed_at_most_alive','never_failed_nonincreasing'))
    assert 'nonincreasing' not in consistency
    assert not (tmp_path/'results/first-failures.csv').exists() and not (tmp_path/'results/alive-entering.json').exists()
    count=len(calls)
    survive.run(tmp_path, config)
    assert len(calls)==count


def test_baseline_remeasures_records_written_under_the_cumulative_rule(tmp_path, monkeypatch):
    config, frozen, commits, observe = legacy_fixture(tmp_path, {(1,'a'):'fail'}, skip='none')
    for i in range(1,8):
        write_json(tmp_path/f'results/builds/{i}.json', dict(sha=str(i), build='ok'))
    adapter = JavaMavenAdapter(tmp_path, config)
    fingerprint = adapter.run_fingerprint(frozen['dev'])
    for row in commits:
        i=row['index']
        for group in frozen:
            methods = observe(i, frozen[group])
            if i>1 and group=='dev':
                # The old tool wrote this marker instead of executing `a` again.
                methods[0] = dict(frozen[group][0], state='dead', flaky=False, message='not executed; failed at index 1')
            write_json(tmp_path/f'results/{"raw" if group=="dev" else "raw-derived"}/{i}-{group}.json',
                       dict(index=i, sha=str(i), group=group, status='evaluated', methods=methods, files=[],
                            input_sha256=fingerprint, runner_sha256=adapter.provenance()))
    calls=[]
    monkeypatch.setattr(survive, 'measurement_session', lambda *a: nullcontext())
    def worker(self, job):
        calls.append(job)
        record=dict(index=job['index'], sha=job['sha'], group=job['group'], status='evaluated', files=[],
                    input_sha256=job['input_sha256'], runner_sha256=job['runner_sha256'], methods=observe(job['index'], job['methods']))
        write_json(self.exp/job['output'], record)
        return record
    monkeypatch.setattr(JavaMavenAdapter, 'worker', worker)
    # Summaries of the cumulative rule, left in the folder by the old tool.
    (tmp_path/'results/first-failures.csv').write_text('index,sha,group,id\n1,1,dev,a\n')
    write_json(tmp_path/'results/alive-entering.json', {'1':{'dev':['a','b','c']}})
    survive.run(tmp_path, config)
    # They are kept, apart from the active results and under the name of their rule.
    assert not (tmp_path/'results/first-failures.csv').exists() and not (tmp_path/'results/alive-entering.json').exists()
    assert (tmp_path/'results/cumulative-rule/first-failures.csv').read_text().endswith('1,1,dev,a\n')
    assert read_json(tmp_path/'results/cumulative-rule/alive-entering.json') == {'1':{'dev':['a','b','c']}}
    assert [(j['index'], [t['id'] for t in j['methods']]) for j in calls] == [(i,['a','b','c']) for i in (0,*range(2,8))]
    assert [r['dev_alive'] for r in read_csv(tmp_path/'results/survival.csv')] == ['3','2','3','3','3','3','3','3']


def test_aggregate_rejects_a_cumulative_rule_marker(tmp_path):
    config, frozen, commits, observe = legacy_fixture(tmp_path, {}, skip='none')
    for i in range(8):
        if i: write_json(tmp_path/f'results/builds/{i}.json', dict(sha=str(i), build='ok'))
        for group in frozen:
            methods = observe(i, frozen[group])
            if i==2: methods[-1]['state']='dead'
            write_json(tmp_path/f'results/{"raw" if group=="dev" else "raw-derived"}/{i}-{group}.json',
                       dict(index=i, sha=str(i) if i else 'anchor', group=group, status='evaluated', methods=methods, files=[]))
    with pytest.raises(ValueError, match='Unknown method state: dead'):
        survive.aggregate(tmp_path, config)


def test_legacy_provenance_compatibility_remains_strict():
    current={**dict.fromkeys(PRE_BOUNDED_COVERAGE, 'new'), 'MethodLauncher.java':'unchanged'}
    previous={**current, **PRE_BOUNDED_COVERAGE}
    assert survival_provenance_matches(previous, current)
    assert not survival_provenance_matches({**previous, 'MethodLauncher.java':'other'}, current)
    assert not survival_provenance_matches({**previous, 'java_worker.py':'unknown'}, current)
    assert not survival_provenance_matches({}, current)


def test_complete_v2_policy_record_is_reused_byte_for_byte(baseline, monkeypatch):
    from test_survival.policy.execute import Runs
    exp,config,_=baseline; b=Baseline(exp,config); steps=Steps(b,build_plan(b)); runs=Runs(b,steps)
    t=test_test('a'); runs.register([t]); path=runs.path(1,execution_id(t))
    write_json(path,dict(coverage_version=2,coverage_status='complete',methods=[dict(t,state='pass',lines=[])]))
    state=exp/f'state/policy-run-{execution_id(t)}-1.json'
    write_json(state,dict(status='completed',config_hash=steps.digest))
    before={p:p.read_bytes() for p in (path,state)}
    monkeypatch.setattr(runs,'initialize',lambda:pytest.fail('Complete legacy record was remeasured'))
    assert reusable_run(runs.get(1,execution_id(t)))
    assert before=={p:p.read_bytes() for p in before}


def policy_fixture(baseline, monkeypatch, states, *, action='reset'):
    """A release policy at index 1 over indices 1..4 with a three-member pool."""
    from test_survival.policy import execute
    exp,config,_=baseline; b=Baseline(exp,config)
    b.execution_config['runner']['workers']['survive']=1
    b.options['set']=[dict(name='policy', trigger='release', action=action)]
    b.curves.append({**b.curves[-1], 'index':'4', 'sha':'sha4'})
    b.by_index[4]=b.curves[-1]
    plan=dict(points=[dict(group='dev-scope', index=1, trigger='release')], pools=[dict(group='dev-scope', index=1)])
    tests=[dict(test_test(n), execution_hash='shared') for n in 'abc']
    monkeypatch.setattr(execute, 'baseline_tests', lambda _: {'dev-scope':[]})
    monkeypatch.setattr(b, 'raw', lambda *a: {'methods':[]})
    monkeypatch.setattr(JavaMavenAdapter, 'build', lambda *a: {'build':'ok'})
    monkeypatch.setattr(JavaMavenAdapter, 'setup_runner', lambda *a: None)
    calls=[]
    def worker(self, job):
        calls.append(deepcopy(job))
        return dict(methods=[dict(t, state=states.get((job['index'],t['id']), 'pass'), lines=[]) for t in job['methods']])
    monkeypatch.setattr(JavaMavenAdapter, 'worker', worker)
    return execute, exp, b, plan, tests, calls


def test_policy_judges_every_segment_member_at_every_evaluated_commit(baseline, monkeypatch):
    # a breaks at 2 and recovers at 3; b breaks at 3 and stays broken.
    execute, exp, b, plan, tests, calls = policy_fixture(baseline, monkeypatch, {(2,'a'):'fail', (3,'b'):'fail', (4,'b'):'fail'})
    out=exp/'results/policy/policy'; out.mkdir(parents=True, exist_ok=True)
    write_json(out/'alive.json', {'1':{'dev-scope':[]}}); (out/'first-failures.csv').write_text('index\n')  # from the old tool
    execute.survive(b,plan,{('dev-scope',1):tests},Steps(b,plan))
    assert sorted(p.name for p in (out/'cumulative-rule').iterdir())==['alive.json','first-failures.csv']
    assert sorted((j['index'],[t['id'] for t in j['methods']]) for j in calls)==[(i,['a','b','c']) for i in (1,2,3,4)]
    rows=[r for r in read_csv(out/'survival.csv') if int(r['index'])>=1 and r['event']==('regenerate' if r['index']=='1' else 'evaluate')]
    assert [(r['index'],r['dev-scope_alive'],r['dev-scope_broken'],r['dev-scope_recovered']) for r in rows]==[
        ('1','3','0','0'), ('2','2','1','0'), ('3','2','1','1'), ('4','2','0','0')]
    assert all(r['dev-scope_segment_denominator']=='3' for r in rows)
    assert [(r['index'],r['id'],r['change']) for r in read_csv(out/'state-changes.csv')]==[('2','shared|A#a','broke'), ('3','shared|A#b','broke'), ('3','shared|A#a','recovered')]
    assert not (out/'alive.json').exists() and not (out/'first-failures.csv').exists()
    result=read_json(exp/'results/policy/runs/shared/4.json')
    assert {t['id']:t['state'] for t in result['methods']}=={'a':'pass','b':'fail','c':'pass'}
    # A completed run is reused whole.
    calls.clear()
    execute.survive(b,plan,{('dev-scope',1):tests},Steps(b,plan))
    assert not calls


@pytest.mark.parametrize('selection', ['all','affected'])
def test_new_segment_starts_from_its_members_verdicts_at_the_regeneration_commit(baseline, monkeypatch, selection):
    # c fails at the regeneration commit (index 1) and passes from index 2 on.
    states={(1,'c'):'fail'}
    execute, exp, b, plan, tests, calls = policy_fixture(baseline, monkeypatch, states)
    if selection=='affected':
        from test_survival.policy import affected
        b.execution_config['survival']['selection']='affected'
        class Measured:
            def __init__(self, b, runs): pass
            def measure(self, index, consumers, *, boundary=False):
                return {(p,g):[dict(t, id=key(t), state=states.get((index,t['id']), 'pass'), lines=[], selection_action='executed',
                                    last_executed_index=index) for t in s['tests']] for p,g,s in consumers}
        monkeypatch.setattr(affected, 'Decisions', Measured)
        monkeypatch.setattr(affected, 'baseline_tests', lambda _: {'dev-scope':[]})
    execute.survive(b,plan,{('dev-scope',1):tests},Steps(b,plan))
    out=exp/'results/policy/policy'
    rows=[r for r in read_csv(out/'survival.csv') if int(r['index'])>=1 and r['event']==('regenerate' if r['index']=='1' else 'evaluate')]
    assert [(r['index'],r['dev-scope_alive'],r['dev-scope_broken'],r['dev-scope_recovered'],r['dev-scope_segment_denominator']) for r in rows]==[
        ('1','2','0','0','3'), ('2','3','0','1','3'), ('3','3','0','0','3'), ('4','3','0','0','3')]
    assert [(r['index'],r['id'],r['change']) for r in read_csv(out/'state-changes.csv')]==[('2','shared|A#c','recovered')]


def test_policy_remeasures_a_cumulative_rule_marker(baseline, monkeypatch):
    execute, exp, b, plan, tests, calls = policy_fixture(baseline, monkeypatch, {(2,'a'):'fail'})
    step=Steps(b,plan)
    # The shape the old tool wrote at index 3 after `a` failed at index 2.
    write_json(exp/'results/policy/runs/shared/3.json', dict(index=3, sha=b.by_index[3]['sha'], status='evaluated', coverage_version=3,
               coverage_status='complete', methods=[dict(t, state='dead' if t['id']=='a' else 'pass', flaky=False, lines=[]) for t in tests]))
    write_json(exp/'state/policy-run-shared-3.json', dict(status='completed', config_hash=step.digest))
    execute.survive(b,plan,{('dev-scope',1):tests},step)
    # Only the marker is measured at index 3; the usable rows of b and c are kept.
    assert sorted((j['index'],[t['id'] for t in j['methods']]) for j in calls)==[(1,['a','b','c']),(2,['a','b','c']),(3,['a']),(4,['a','b','c'])]
    assert {t['id']:t['state'] for t in read_json(exp/'results/policy/runs/shared/3.json')['methods']}=={'a':'pass','b':'pass','c':'pass'}
    assert read_csv(exp/'results/policy/policy/survival.csv')[-1]['dev-scope_alive']=='3'


def test_partial_pool_executes_every_selected_member(baseline, monkeypatch):
    from test_survival.policy.execute import Runs
    exp,config,_=baseline; b=Baseline(exp,config); runs=Runs(b,Steps(b,build_plan(b)))
    tests=[dict(test_test(n),execution_hash='shared') for n in ('passing','broken','unused')]
    runs.register(tests); runs.ready=True; jobs=[]
    monkeypatch.setattr(runs.adapter,'build',lambda *a: {'build':'ok'})
    def worker(job):
        jobs.append(job)
        return dict(methods=[dict(t,state='fail' if t['id']=='broken' else 'pass',lines=[]) for t in job['methods']])
    monkeypatch.setattr(runs.adapter,'worker',worker)
    runs.run_index(2,{'shared'},members={key(tests[0]),key(tests[1])})
    result=runs.get(2,'shared')
    assert len(jobs)==1 and [t['id'] for t in jobs[0]['methods']]==['passing','broken']
    assert {t['id']:t['state'] for t in result['methods']}=={'passing':'pass','broken':'fail','unused':'not-selected'}
    assert result['coverage_status']=='complete'
    # The broken member is requested again at the next index.
    runs.run_index(3,{'shared'},members={key(tests[0]),key(tests[1])})
    assert [t['id'] for t in jobs[1]['methods']]==['passing','broken']


def test_historical_provenances_match_real_records(tmp_path):
    """Previous records are rebuilt from the live provenance plus each era's
    recorded hashes, so a file this branch changed but the era map omits would
    fail the comparison (the defect reported on PR #25)."""
    from test_survival.adapters.run_reuse import HISTORICAL, PRE_MULTI_RELEASE
    from test_survival.adapters.java_worker import production_class_dirs
    config=validate({'name':'x','project':{'repo':str(tmp_path)},'anchor':'t','generators':[]})
    current=JavaMavenAdapter(tmp_path, config).provenance()
    for era in HISTORICAL:
        assert set(era) <= set(current)
        previous={**current, **era}
        assert previous != current
        assert survival_provenance_matches(previous, current)
        changed=[k for k in current if previous[k] != current[k]]
        assert set(changed) == set(era), 'every file that differs must be listed in the era map'
        assert not survival_provenance_matches({**previous, 'MethodLauncher.java':'other'}, current)
    assert not survival_provenance_matches({**current, 'java_maven.py':PRE_MULTI_RELEASE['java_maven.py']}, current)
    classes=tmp_path/'classes'
    for d in ('org/xbill', 'com', 'META-INF/versions/11/org/xbill'):
        (classes/d).mkdir(parents=True)
    assert [p.name for p in production_class_dirs(classes)]==['com','org']
    assert production_class_dirs(tmp_path/'missing')==[tmp_path/'missing']


def test_run_group_never_reuses_failed_coverage_records(tmp_path, monkeypatch):
    config=validate({'name':'x','project':{'repo':str(tmp_path)},'anchor':'t','generators':[]})
    adapter=JavaMavenAdapter(tmp_path, config)
    methods=[dict(id='A#a', **{'class':'A'}, method='a', file='dev/src-test-t/java/A.java')]
    (tmp_path/'dev/src-test-t/java').mkdir(parents=True); (tmp_path/'dev/src-test-t/java/A.java').write_text('class A {}')
    write_json(tmp_path/'results/builds/3.json', dict(sha='sha3', build='ok'))
    fingerprint=adapter.run_fingerprints(methods)[0]
    failed=dict(status='coverage-fail', sha='sha3', input_sha256=fingerprint, runner_sha256=adapter.provenance(), methods=[dict(m, state='pass') for m in methods], files=[])
    write_json(tmp_path/'results/raw-coverage/3-dev.json', failed)
    calls=[]
    monkeypatch.setattr(JavaMavenAdapter, 'worker', lambda self, job: calls.append(job) or dict(status='evaluated', methods=[]))
    adapter.run_group(3, 'dev', methods, 'B')
    assert len(calls)==1, 'a coverage-fail record must be re-measured, not reused'
    good=dict(failed, status='evaluated')
    write_json(tmp_path/'results/raw-coverage/3-dev.json', good)
    assert adapter.run_group(3, 'dev', methods, 'B')==good and len(calls)==1


def test_fill_keeps_the_members_passing_at_the_trigger_commit(baseline, monkeypatch):
    """x fails at 2 and passes again at 3; y fails at 3. A fill at 3 keeps x and z
    and replaces y alone, within y's unit."""
    from test_survival.policy import execute
    exp,config,_=baseline; b=Baseline(exp,config); b.dev={}
    b.execution_config['runner']['workers']['survive']=1
    b.options['set']=[dict(name='fill', trigger='threshold', action='fill')]
    b.curves.append({**b.curves[-1], 'index':'4', 'sha':'sha4'}); b.by_index[4]=b.curves[-1]
    plan=dict(points=[dict(group='dev-scope', index=3, trigger='threshold')], pools=[dict(group='dev-scope', index=3)])
    members=[dict(test_test(n, unit), origin_id='origin-'+n) for n,unit in (('x','U1'),('y','U1'),('z','U2'))]
    pool=[test_test(n, unit, 'new') for n,unit in (('n1','U1'),('n2','U1'),('n3','U2'))]
    failing={(2,'x'),(3,'y')}
    monkeypatch.setattr(execute, 'baseline_tests', lambda _: {'dev-scope':members})
    monkeypatch.setattr(b, 'raw', lambda index, group: {'methods':[dict(t, id=t['origin_id'], state='fail' if (index,t['method']) in failing else 'pass', flaky=False)
                                                                  for t in members]})
    monkeypatch.setattr(JavaMavenAdapter, 'build', lambda *a: {'build':'ok'})
    monkeypatch.setattr(JavaMavenAdapter, 'setup_runner', lambda *a: None)
    calls=[]
    def worker(self, job):
        calls.append((job['index'], sorted(t['method'] for t in job['methods'])))
        return dict(methods=[dict(t, state='pass', lines=[]) for t in job['methods']])
    monkeypatch.setattr(JavaMavenAdapter, 'worker', worker)
    execute.survive(b,plan,{('dev-scope',3):pool},Steps(b,plan))
    out=exp/'results/policy/fill'
    first, second = read_json(out/'segments.json')['dev-scope']
    assert second['start']==3 and second['segment_denominator']==3
    assert second['carried']==[key(members[0]), key(members[2])]
    entered=[t for t in second['tests'] if t['composition']=='new']
    assert len(entered)==1 and entered[0]['unit']=='U1' and entered[0]['method'] in ('n1','n2')
    rows=[(r['index'],r['event'],r['dev-scope_alive'],r['dev-scope_broken'],r['dev-scope_recovered']) for r in read_csv(out/'survival.csv')]
    assert rows==[('0','evaluate','3','0','0'), ('1','evaluate','3','0','0'), ('2','evaluate','2','1','0'),
                  ('3','evaluate','2','1','1'), ('3','regenerate','3','0','0'), ('4','evaluate','3','0','0')]
    composition=sorted(['x','z',entered[0]['method']])
    assert calls==[(3,composition),(4,composition)]
