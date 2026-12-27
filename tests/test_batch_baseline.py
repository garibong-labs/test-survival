from contextlib import nullcontext
from copy import deepcopy
import hashlib
import subprocess

import pytest

from test_survival.config import ConfigError, validate, stage_hash, STAGES
from test_survival.io import read_json, read_csv, write_json, write_csv, resolve_path, result_exists
from test_survival.adapters.java_maven import JavaMavenAdapter
from test_survival.stages import batch, survive, cover
from test_survival.progress import items


def fixture(exp):
    config=validate(dict(name='batch',anchor='t',project={'repo':str(exp)},
                        survival={'execution':'batch'},range={'skip_untouched':'main-sources'},
                        dev={'groups':[{'name':'dev'}, {'name':'child','derive_from':'dev'}]},
                        generators=[{'name':'o','method':'ouedraogo','impl':'native'}]))
    groups={}
    for group,path,names in [('dev','dev/src-test-t/java/T.java','ab'),('o','generated/o/round1/sources/A/ZSL/G.java','c')]:
        source=exp/path;source.parent.mkdir(parents=True,exist_ok=True);source.write_text('class '+source.stem+' {}')
        groups[group]=[dict(id=path+'|'+source.stem+'|'+n,file=path,**{'class':source.stem},method=n,kind='plain') for n in names]
    groups['child']=[groups['dev'][1]]
    write_json(exp/'results/frozen-denominators.json',groups)
    write_json(exp/'results/denominators.json',{g:len(ts) for g,ts in groups.items()})
    write_json(exp/'results/anchor.json',dict(sha='t',date='date'))
    write_json(exp/'population/scope.json',dict(classes=[dict(file='src/main/java/A.java',**{'class':'A'})]))
    commits=[dict(index=i,sha=str(i),date='date',subject='change',**{'changes-src-main':'no' if i in (1,3) else 'yes','changes-pom':'no'}) for i in range(1,7)]
    write_csv(exp/'results/commits.csv',commits,list(commits[0]))
    write_json(exp/'results/commit-paths.json',{str(i):['README.md' if i in (1,3) else 'src/main/java/A.java'] for i in range(1,7)})
    for i in range(7):write_json(exp/f'results/builds/{i}.json',dict(sha=str(i) if i else 't',build='fail' if i==5 else 'skipped-untouched' if i in (1,3) else 'ok'))
    return config


def setup_worker(monkeypatch, jobs, missing=False):
    monkeypatch.setattr(batch,'measurement_session',lambda *args:nullcontext())
    monkeypatch.setattr(cover,'measurement_session',lambda *args:nullcontext())
    monkeypatch.setattr(JavaMavenAdapter,'git',lambda *args:'--- a/src/main/java/A.java\n+++ b/src/main/java/A.java\n@@ -1,2 +1,2 @@\n-old\n+new')
    def worker(self,job):
        jobs.append(deepcopy(job))
        return dict(index=job['index'],sha=job['sha'],status='evaluated',coverage_version=3,
                    coverage_status='missing' if missing else 'complete',coverage_reason='timeout' if missing else '',
                    universe=[['src/main/java/A.java',1],['src/main/java/A.java',2]],files=[],compile=[],runs=[],
                    methods=[dict(t,state='fail' if t['method']=='a' and job['index'] else 'pass',message='',
                                  **({} if missing and job['index'] else {'lines':[['src/main/java/A.java',2 if t['method']=='b' else 1]]})) for t in job['methods']])
    monkeypatch.setattr(JavaMavenAdapter,'worker',worker)


@pytest.mark.parametrize('workers',[1,3])
def test_batch_scope_projection_carries_and_resume(tmp_path,monkeypatch,workers):
    config=fixture(tmp_path);config['runner']['workers']['survive']=workers
    jobs=[];setup_worker(monkeypatch,jobs)
    survive.run(tmp_path,config);cover.run(tmp_path,config)
    assert [j['index'] for j in jobs].count(0)==1 and {j['index'] for j in jobs}=={0,2,4,6}
    assert all(len([t for t in j['methods'] if t['method']=='b'])==1 for j in jobs)
    # `a` fails from index 2 on and is still requested at every evaluated index.
    assert all(len([t for t in j['methods'] if t['method']=='a'])==1 for j in jobs)
    assert read_json(tmp_path/'results/coverage-index-aliases.json')=={'1':0,'3':2}
    rows=read_csv(tmp_path/'results/survival.csv')
    assert [r['dev_alive'] for r in rows]==['2','2','1','1','1','1','1']
    assert [r['evaluated'] for r in rows]==['yes','no','yes','no','yes','no','yes']
    assert [(r['index'],r['group'],r['change']) for r in read_csv(tmp_path/'results/state-changes.csv')]==[('2','dev','broke')]
    outcomes={(r['group'],r['id'].rsplit('|',1)[-1]):(r['outcome'],r['broken_commits']) for r in read_csv(tmp_path/'results/test-outcomes.csv')}
    assert outcomes['dev','a']==('broken-at-end','3') and outcomes['dev','b']==('always-pass','0')
    coverage={int(r['index']):r for r in read_csv(tmp_path/'results/changed-lines.csv')}
    assert coverage[2]['scope_dev_covered']=='2'
    # The failing `a` still executes line 1; only `b` counts toward the passing-only value.
    assert coverage[2]['scope_dev_covered_passing']=='1'
    assert coverage[4]['scope_dev_covered']=='2' and coverage[4]['scope_dev_covered_passing']=='1' and coverage[4]['scope_child_covered']=='1'
    assert coverage[4]['dev_broken']=='0' and coverage[2]['dev_broken']=='1'
    assert coverage[5]['scope_dev_covered']==''
    assert all(r['all_executable']==r['other_dev_covered']=='' for r in coverage.values())
    assert not list((tmp_path/'results/coverage').glob('*.xml*'))
    assert not list((tmp_path/'results/raw').glob('1-dev.json'))  # compressed skip marker
    assert read_json(tmp_path/'results/raw/1-dev.json')['status']=='skipped-untouched'
    before=len(jobs)
    survive.run(tmp_path,config);cover.run(tmp_path,config)
    assert len(jobs)==before
    complete,total,_=items(tmp_path,'survive',config,{})
    assert len(complete)==total==7  # index 0 (the anchor t) and six commits
    complete,total,_=items(tmp_path,'cover',config,{})
    assert len(complete)==total
    assert batch.stage_complete(tmp_path,config,'survive')
    from test_survival.io import resolve_path
    resolve_path(tmp_path/'results/raw/2-dev.json').unlink()
    assert not batch.stage_complete(tmp_path,config,'survive')
    survive.run(tmp_path,config)
    assert len(jobs)==before


def test_missing_lines_remain_unavailable_and_remeasure_keeps_verdict(tmp_path,monkeypatch):
    config=fixture(tmp_path);config['runner']['workers']['survive']=1
    jobs=[];setup_worker(monkeypatch,jobs,missing=True)
    survive.run(tmp_path,config);cover.run(tmp_path,config)
    before=(tmp_path/'results/survival.csv').read_bytes()
    assert read_json(tmp_path/'results/raw-coverage/2-dev.json')['coverage_status']=='missing'
    assert read_json(tmp_path/'results/coverage-consistency.json')['missing']
    setup_worker(monkeypatch,jobs)
    survive.run(tmp_path,config);cover.run(tmp_path,config)
    assert (tmp_path/'results/survival.csv').read_bytes()==before
    assert read_json(tmp_path/'results/raw-coverage/2-dev.json')['coverage_status']=='complete'


def test_mode_hash_boundaries_and_historical_raw_fingerprint(tmp_path):
    raw=dict(name='test',anchor='t',project={'repo':str(tmp_path)})
    legacy=validate(raw);changed=validate({**raw,'survival':{'execution':'batch'}})
    assert [stage_hash(legacy,s)!=stage_hash(changed,s) for s in STAGES]==[False]*3+[True]*3
    a=JavaMavenAdapter(tmp_path,legacy)
    original=deepcopy(legacy);original['survival'].pop('execution')
    assert a.run_fingerprints([])==JavaMavenAdapter(tmp_path,original).run_fingerprints([])
    assert changed['survival']['flaky_rerun']==1  # accepted, ignored by batch measurement


def test_frozen_helper_addition_stops_batch(tmp_path,monkeypatch):
    config=fixture(tmp_path);jobs=[];setup_worker(monkeypatch,jobs)
    survive.run(tmp_path,config)
    measured=len(jobs)
    (tmp_path/'dev/src-test-t/java/Helper.java').write_text('class Helper {}')
    with pytest.raises(RuntimeError, match='added java/Helper.java'):
        survive.run(tmp_path,config)
    assert len(jobs)==measured


from test_junit4 import java_environment
from test_policy import baseline
from test_survival.policy.baseline import Baseline
from test_survival.policy.execute import Runs, baseline_tests
from test_survival.policy.pipeline import Steps
from test_survival.policy.plan import build_plan


def test_jit_profile_is_part_of_every_batch_row_and_never_resumes_the_other(tmp_path, monkeypatch):
    """A test can observe its JVM's JIT tiers: rows of one profile are not the other's rows."""
    monkeypatch.delenv('SURVIVAL_JVM_TEST_TIERS', raising=False)
    config = fixture(tmp_path)
    jobs = []; setup_worker(monkeypatch, jobs)
    survive.run(tmp_path, config)
    default_jobs = len(jobs)
    published = {i: read_json(tmp_path/f'results/baseline-batches/{i}.json') for i in (0, 2, 4, 6)}
    assert all('test_jvm_tiers' not in row for row in published.values())
    assert batch.stage_complete(tmp_path, config, 'survive')
    # Opting in: nothing measured under the default profile counts as measured.
    monkeypatch.setenv('SURVIVAL_JVM_TEST_TIERS', 'first')
    assert not batch.stage_complete(tmp_path, config, 'survive')
    assert batch.Measurements(tmp_path, config, 'survive', record=False).cached(0, 't') is None
    survive.run(tmp_path, config)
    assert sorted(j['index'] for j in jobs[default_jobs:]) == sorted(j['index'] for j in jobs[:default_jobs]) == [0, 2, 4, 6]
    first = {i: read_json(tmp_path/f'results/baseline-batches/{i}.json') for i in (0, 2, 4, 6)}
    assert all(row['test_jvm_tiers'] == 'first' and row['input_sha256'] != published[i]['input_sha256'] for i, row in first.items())
    assert len({row['input_sha256'] for row in first.values()}) == 1
    assert batch.stage_complete(tmp_path, config, 'survive')
    before = len(jobs)
    survive.run(tmp_path, config)
    assert len(jobs) == before
    # Leaving the profile: the first-tier rows are not default rows either.
    monkeypatch.delenv('SURVIVAL_JVM_TEST_TIERS')
    assert not batch.stage_complete(tmp_path, config, 'survive')
    # A default row keeps the identity it was published with.
    assert batch.Measurements(tmp_path, config, 'survive', record=False).digest == published[0]['input_sha256']


def test_single_stage_runs_refuse_batch_rows_of_the_other_jit_profile(tmp_path, monkeypatch):
    """`survival run --stage` checks its earlier stages itself: no full run revisits them."""
    from test_survival import pipeline
    monkeypatch.delenv('SURVIVAL_JVM_TEST_TIERS', raising=False)
    config = fixture(tmp_path)
    jobs = []; setup_worker(monkeypatch, jobs)
    for stage in STAGES[:STAGES.index('survive')]:
        write_json(tmp_path/f'state/{stage}.json', dict(status='completed', config_hash=stage_hash(config, stage)))
    run = lambda stage: pipeline.run(tmp_path, config, stage=stage, no_panel=True, no_progress=True)
    rows = lambda: {i: read_json(tmp_path/f'results/baseline-batches/{i}.json').get('test_jvm_tiers', 'default') for i in (0, 2, 4, 6)}
    run('survive'); run('cover')
    assert rows() == dict.fromkeys((0, 2, 4, 6), 'default')
    measured = len(jobs)
    monkeypatch.setenv('SURVIVAL_JVM_TEST_TIERS', 'first')
    for stage in ('cover', 'report'):
        with pytest.raises(pipeline.PipelineError, match=f'{stage} requires completed, current stage survive: its batch records are not of the current measurement'):
            run(stage)
    assert len(jobs) == measured and rows() == dict.fromkeys((0, 2, 4, 6), 'default')
    run('survive'); run('cover')
    assert sorted(j['index'] for j in jobs[measured:]) == [0, 2, 4, 6] and rows() == dict.fromkeys((0, 2, 4, 6), 'first')
    monkeypatch.delenv('SURVIVAL_JVM_TEST_TIERS')
    with pytest.raises(pipeline.PipelineError, match='cover requires completed, current stage survive'):
        run('cover')
    assert rows() == dict.fromkeys((0, 2, 4, 6), 'first')


@pytest.mark.parametrize('tiers', [None, 'first'])
def test_single_stage_runs_build_on_current_rows_whose_coverage_is_unavailable(tmp_path, monkeypatch, tiers):
    """A coverage timeout leaves verdicts of the selected measurement: cover and
    report record the gap. Only rows of another measurement are refused."""
    from test_survival import pipeline
    if tiers:
        monkeypatch.setenv('SURVIVAL_JVM_TEST_TIERS', tiers)
    else:
        monkeypatch.delenv('SURVIVAL_JVM_TEST_TIERS', raising=False)
    config = fixture(tmp_path); config['runner']['workers']['survive'] = 1
    jobs = []; setup_worker(monkeypatch, jobs, missing=True)
    for stage in STAGES[:STAGES.index('survive')]:
        write_json(tmp_path/f'state/{stage}.json', dict(status='completed', config_hash=stage_hash(config, stage)))
    run = lambda stage: pipeline.run(tmp_path, config, stage=stage, no_panel=True, no_progress=True)
    run('survive')
    # The repair predicate still asks for these rows again; the prerequisite does not.
    assert not batch.stage_complete(tmp_path, config, 'survive') and batch.stage_evidence_current(tmp_path, config, 'survive')
    measured = len(jobs)
    run('cover')
    assert len(jobs) == measured
    assert read_json(tmp_path/'results/raw-coverage/2-dev.json')['coverage_status'] == 'missing'
    assert read_json(tmp_path/'results/coverage-consistency.json')['missing']
    assert read_json(tmp_path/'state/cover.json')['status'] == 'completed'
    # Report has the same prerequisites (its own work needs the runner, so only they run here).
    admitted = []
    with monkeypatch.context() as patched:
        patched.setattr(pipeline, '_run', lambda exp, config, *, selected, **_: admitted.append(selected))
        run('report')
    assert admitted == [('report',)] and len(jobs) == measured
    # The same rows are another measurement's under the other profile.
    if tiers:
        monkeypatch.delenv('SURVIVAL_JVM_TEST_TIERS')
    else:
        monkeypatch.setenv('SURVIVAL_JVM_TEST_TIERS', 'first')
    with pytest.raises(pipeline.PipelineError, match='cover requires completed, current stage survive: its batch records are not of the current measurement'):
        run('cover')


def test_policy_measures_under_the_baselines_jit_profile(baseline, monkeypatch):
    exp, config, _ = baseline
    monkeypatch.delenv('SURVIVAL_JVM_TEST_TIERS', raising=False)
    b = Baseline(exp, config)
    monkeypatch.setenv('SURVIVAL_JVM_TEST_TIERS', 'first')
    with pytest.raises(ConfigError, match='Baseline was measured with SURVIVAL_JVM_TEST_TIERS=default'):
        Baseline(exp, config)
    # Policy steps recorded under one profile are refused under the other.
    monkeypatch.delenv('SURVIVAL_JVM_TEST_TIERS')
    default = Steps(b, build_plan(b))
    default('probe', lambda: None)
    default('probe', lambda: pytest.fail('a completed step ran again'))
    write_json(b.path/'results/baseline-batches/0.json', dict(test_jvm_tiers='first'))
    monkeypatch.setenv('SURVIVAL_JVM_TEST_TIERS', 'first')
    first = Baseline(exp, config)
    step = Steps(first, build_plan(first))
    assert step.digest != default.digest
    with pytest.raises(ConfigError, match='Policy inputs changed'):
        step('probe', lambda: pytest.fail('a step of the other profile was resumed'))
    monkeypatch.delenv('SURVIVAL_JVM_TEST_TIERS')
    with pytest.raises(ConfigError, match='Baseline was measured with SURVIVAL_JVM_TEST_TIERS=first'):
        Baseline(exp, config)


def test_policy_imports_batch_lines_without_execution(baseline,monkeypatch):
    exp,config,_=baseline;b=Baseline(exp,config)
    frozen=baseline_tests(b);steps=Steps(b,build_plan(b));runs=Runs(b,steps)
    for group,tests in frozen.items():
        runs.register(tests)
        raw=b.raw(1,group)
        by_id={t['origin_id']:t for t in tests}
        raw.update(execution='batch',coverage_version=3,sha=b.by_index[1]['sha'])
        for t in raw['methods']:
            t.update(execution_hash=by_id[t['id']]['execution_hash'],lines=[['src/main/java/A.java',1]])
        write_json(b.raw_path(1,group),raw)
    monkeypatch.setattr(runs.adapter,'worker',lambda *_:pytest.fail('batch baseline was reexecuted'))
    runs.run_index(1,sorted(runs.catalog))
    assert all(read_json(runs.path(1,h))['measurement_source']=='batch baseline' for h in runs.catalog)


@pytest.mark.java_integration
def test_scope_universe_without_tests_or_probe_data(tmp_path,java_environment):
    image,libs=java_environment
    root=__import__('pathlib').Path(__file__).parents[1]
    (tmp_path/'A.java').write_text('package fixture; public class A { public int a() { return 1; } }')
    (tmp_path/'Other.java').write_text('package fixture; public class Other { public int b() { return 2; } }')
    (tmp_path/'scope.txt').write_text('src/main/java/fixture/A.java\n')
    script='''from pathlib import Path
import subprocess
cp=':'.join(str(p) for p in Path('/libs').glob('*.jar') if 'jacoco' not in p.name or '0.8.14' in p.name)
subprocess.run(['javac','-d','/out/classes','/out/A.java','/out/Other.java'],check=True)
subprocess.run(['javac','-cp',cp,'-d','/out/helper','/helpers/PerTestCoverage.java','/helpers/PerTestCoverageLoader.java'],check=True)
subprocess.run(['java','-cp','/out/helper:'+cp,'PerTestCoverage','--universe','/out/classes','/out/lines.tsv','/out/scope.txt'],check=True)
'''
    subprocess.run(['docker','run','--rm','--network','none','-v',str(root/'src/test_survival/adapters/java')+':/helpers:ro',
                    '-v',str(libs)+':/libs:ro','-v',str(tmp_path)+':/out',image,'python3','-c',script],check=True,timeout=120,capture_output=True)
    assert (tmp_path/'lines.tsv').read_text()=='src/main/java/fixture/A.java\t1\n'
    assert not list(tmp_path.rglob('*.exec')) and not list(tmp_path.rglob('*.xml'))


@pytest.mark.parametrize('with_generator',[False, True])
@pytest.mark.parametrize('selection_evidence',['tagged','legacy','mixed'])
def test_local_children_inherit_imported_batch_parent(tmp_path, monkeypatch, with_generator, selection_evidence):
    import yaml
    from test_survival.dev_results import import_results, file_hash
    from test_survival.rules.dev_denominator import denominator_file
    source, target = tmp_path/'source', tmp_path/'target'
    configs = {}
    jobs = []; setup_worker(monkeypatch, jobs)
    for exp in (source, target):
        c = fixture(exp); c['project']['repo'] = str(tmp_path/'repo')
        c['runner']['workers']['survive']=1
        if exp == source:
            c['dev']['groups'] = c['dev']['groups'][:1]
            frozen = read_json(exp/'results/frozen-denominators.json'); frozen.pop('child')
        else:
            leaf = dict(c['dev']['groups'][1], name='leaf', derive_from='child')
            c['dev']['groups'].append(leaf)
            frozen = read_json(exp/'results/frozen-denominators.json')
            frozen = {'leaf':frozen['child'], 'child':frozen['child'], 'o':frozen['o'], 'dev':frozen['dev']}
        if not with_generator:
            c['generators'] = []; frozen.pop('o')
        write_json(exp/'results/frozen-denominators.json', frozen)
        write_json(exp/'results/denominators.json', {g:len(ts) for g,ts in frozen.items()})
        for i,g in enumerate(c['dev']['groups']):
            write_csv(exp/denominator_file(g,i), frozen[g['name']], list(frozen[g['name']][0]))
        (exp/'experiment.yaml').write_text(yaml.safe_dump(dict(name='fixture', anchor='t',
            project=c['project'], survival={'execution':'batch'}, range={'skip_untouched':'main-sources'}, dev={'groups':c['dev']['groups']})))
        configs[exp] = c
    survive.run(source,configs[source]); cover.run(source,configs[source])
    if selection_evidence != 'tagged':
        from test_survival.io import logical_glob
        from test_survival.selection import FIELDS
        for folder in ('raw','baseline-batches'):
            for path in logical_glob(source/'results'/folder, '*.json'):
                raw=read_json(path)
                raw.pop('selection_counts',None)
                for row in raw.get('methods',[]):
                    for field in FIELDS:row.pop(field,None)
                    if selection_evidence=='mixed' and raw.get('index')==4 and row['method']=='b':
                        row.update(selection_action='carried',carried_from_index=2,last_executed_index=2,last_executed_sha='2')
                write_json(path,raw,compress=True)
    source_bytes = {p:p.read_bytes() for p in source.rglob('*') if p.is_file()}
    provenance = import_results(target,source,configs[target])
    write_json(target/'state/import.json', {'dev-results':provenance})
    sessions=[]
    monkeypatch.setattr(batch,'measurement_session',lambda adapter,phase,enabled:sessions.append(enabled) or nullcontext())
    jobs.clear()
    original = JavaMavenAdapter.worker
    def disagree(self,job):
        raw = original(self,job)
        for t in raw['methods']:
            if t['method']=='b':t.update(state='fail',lines=[])
        return raw
    monkeypatch.setattr(JavaMavenAdapter,'worker',disagree)
    survive.run(target,configs[target]); cover.run(target,configs[target])
    from test_survival.report.consistency import build
    summary=build(target,configs[target])
    carried=int(selection_evidence=='mixed')
    # `a` fails from index 2 on and is executed at 2, 4 and 6 all the same.
    assert summary['selection_totals']['dev']==dict(executed=6-carried,carried=carried)
    assert summary['selection_anchor']['dev']==dict(executed=2,carried=0)
    for g in ('child','leaf'):
        assert summary['selection_totals'][g]==dict(executed=3-carried,carried=carried)
        assert summary['selection_anchor'][g]==dict(executed=1,carried=0)
    assert bool(jobs)==with_generator
    assert sessions==[with_generator]
    assert all(t['method']=='c' for j in jobs for t in j['methods'])
    for index in (2,4,6):
        parent = read_json(target/f'results/raw/{index}-dev.json')
        for g in ('child','leaf'):
            child = read_json(target/f'results/raw-derived/{index}-{g}.json')
            assert child['methods']==[t for t in parent['methods'] if t['method']=='b']
            assert child['derived_from']==('dev' if g=='child' else 'child')
            action='carried' if selection_evidence=='mixed' and index==4 else 'executed'
            assert child['selection_counts']==dict(executed=int(action=='executed'),carried=int(action=='carried'))
            assert any(r['covered']=='yes' for r in read_csv(target/f'results/coverage/{index}-{g}-lines.csv'))
    assert all(file_hash(target/p)==h for p,h in provenance['files'].items())
    assert all(p.read_bytes()==data for p,data in source_bytes.items())
    before = len(jobs)
    assert batch.stage_complete(target,configs[target],'survive')
    survive.run(target,configs[target])
    assert len(jobs)==before


@pytest.mark.parametrize('repair_state',['compile-fail','absent'])
def test_nonexecuting_coverage_repair_is_retried(tmp_path,monkeypatch,repair_state):
    config=fixture(tmp_path);config['runner']['workers']['survive']=1
    jobs=[];setup_worker(monkeypatch,jobs,missing=True)
    survive.run(tmp_path,config);cover.run(tmp_path,config)
    before=(tmp_path/'results/survival.csv').read_bytes()
    setup_worker(monkeypatch,jobs)
    original=JavaMavenAdapter.worker
    def unavailable(self,job):
        raw=original(self,job)
        for t in raw['methods']:
            if job['index']==2 and t['method']=='a':t.update(state=repair_state,lines=[])
        return raw
    monkeypatch.setattr(JavaMavenAdapter,'worker',unavailable)
    survive.run(tmp_path,config);cover.run(tmp_path,config)
    assert read_json(tmp_path/'results/raw-coverage/2-dev.json')['coverage_status']=='missing'
    assert not batch.stage_complete(tmp_path,config,'survive')
    setup_worker(monkeypatch,jobs);start=len(jobs)
    survive.run(tmp_path,config);cover.run(tmp_path,config)
    assert [(j['index'],[t['method'] for t in j['methods']]) for j in jobs[start:]]==[(2,['a'])]
    assert (tmp_path/'results/survival.csv').read_bytes()==before
    assert read_json(tmp_path/'results/raw-coverage/2-dev.json')['coverage_status']=='complete'
    assert batch.stage_complete(tmp_path,config,'survive')


@pytest.mark.parametrize('first,ran',[('absent',False),('compile-fail',False),('fail',True)])
def test_a_non_running_verdict_without_lines_is_zero_coverage(tmp_path,monkeypatch,first,ran):
    """A fallback records the method without lines. A verdict of not running holds
    no executed line, so nothing is missing; a verdict that ran needs its lines."""
    config=fixture(tmp_path);config['runner']['workers']['survive']=1
    jobs=[];setup_worker(monkeypatch,jobs)
    original=JavaMavenAdapter.worker
    def degraded(self,job):
        raw=original(self,job)
        for t in raw['methods']:
            if job['index'] and t['method']=='a':t['state']=first;t.pop('lines')
        return raw
    monkeypatch.setattr(JavaMavenAdapter,'worker',degraded)
    survive.run(tmp_path,config);cover.run(tmp_path,config)
    coverage={int(r['index']):r for r in read_csv(tmp_path/'results/changed-lines.csv')}
    assert batch.stage_complete(tmp_path,config,'survive')==(not ran)
    # Only `b` ran a changed line. With a lineless `fail` the group's value is unavailable.
    assert (coverage[2]['scope_dev_covered'],coverage[2]['scope_dev_covered_passing'])==(('','') if ran else ('1','1'))
    before=(tmp_path/'results/survival.csv').read_bytes()
    def confirmed(self,job):
        raw=original(self,job)
        for t in raw['methods']:
            if t['method']=='a':t.update(state='absent',lines=[])
        return raw
    monkeypatch.setattr(JavaMavenAdapter,'worker',confirmed)
    start=len(jobs);survive.run(tmp_path,config);cover.run(tmp_path,config)
    assert (len(jobs)==start)==(not ran)  # no retry for a verdict of not running
    assert (tmp_path/'results/survival.csv').read_bytes()==before
    row=next(t for t in read_json(tmp_path/'results/raw/2-dev.json')['methods'] if t['method']=='a')
    assert row['state']==first and row.get('remeasured_state')==('absent' if ran else None)
    # A retry that does not run the method cannot stand in for a verdict that ran.
    assert batch.stage_complete(tmp_path,config,'survive')==(not ran)


def earlier_rule(monkeypatch):
    """The rule of the merged tool: every row needs `lines`, also one that did not run."""
    rule=lambda row:'lines' in row and row.get('remeasured_state') in (None,'pass','fail')
    monkeypatch.setattr(batch,'usable_lines',rule);monkeypatch.setattr(cover,'usable_lines',rule)


def lineless_absent(monkeypatch):
    original=JavaMavenAdapter.worker
    def degraded(self,job):
        raw=original(self,job)
        for t in raw['methods']:
            if job['index'] and t['method']=='a':t['state']='absent';t.pop('lines')
        return raw
    monkeypatch.setattr(JavaMavenAdapter,'worker',degraded)


def test_the_batch_module_keeps_its_measurement_key():
    """`Measurements` hashes the module's bytes into the key of every batch record.
    An edit makes a completed experiment measure every test again on resume and drop
    its saved verdicts. Change the module only together with an entry in the
    equivalence tables of `adapters/run_reuse.py` (both universes), then this digest."""
    from test_survival.adapters.run_reuse import frozen_tree_fingerprint
    from pathlib import Path
    digest=hashlib.sha256(Path(batch.__file__).read_bytes()).hexdigest()
    assert frozen_tree_fingerprint(digest)=='a29009b0b79370f87bab08fc6b9938f4557d18372c4e3fe3456c14aa0de8dd39'


@pytest.mark.parametrize('lineless,dev_cell', [('b', '1'), ('a', '')])
def test_only_a_method_passing_at_t_can_make_the_groups_coverage_unavailable(tmp_path, monkeypatch, lineless, dev_cell):
    """b does not pass at t, so no line of it is the group's coverage: its lines
    missing at an index leave the group's line map as it is. a is followed, and
    its lines missing there make the group's coverage unavailable as before."""
    config = fixture(tmp_path); config['runner']['workers']['survive'] = 1
    jobs = []; setup_worker(monkeypatch, jobs)
    worker = JavaMavenAdapter.worker
    def measured(self, job):
        raw = worker(self, job)
        for t in raw['methods']:
            if job['index'] == 0 and t['method'] == 'b': t.update(state='error', message='first line')
            if job['index'] == 2 and t['method'] == lineless: del t['lines']
        return raw
    monkeypatch.setattr(JavaMavenAdapter, 'worker', measured)
    survive.run(tmp_path, config); cover.run(tmp_path, config)
    # The measurement lacks lines of a frozen method either way, and says so.
    assert read_json(tmp_path/'results/raw/2-dev.json')['coverage_status'] == 'missing'
    record = read_json(tmp_path/'results/raw-coverage/2-dev.json')
    assert [t['id'].rsplit('|',1)[-1] for t in record['methods']] == ['a', 'b']
    assert record['coverage_status'] == ('missing' if lineless == 'a' else 'complete')
    assert result_exists(tmp_path/'results/coverage/2-dev-lines.csv') == (lineless == 'b')
    # child is b alone: it follows no method, so it has a line map with no covered line.
    assert [r['covered'] for r in read_csv(tmp_path/'results/coverage/2-child-lines.csv')] == ['no', 'no']
    row = {int(r['index']): r for r in read_csv(tmp_path/'results/changed-lines.csv')}[2]
    assert (row['scope_dev_covered'], row['scope_child_covered']) == (dev_cell, '0')
    missing = read_json(tmp_path/'results/coverage-consistency.json')['missing']
    assert (dict(index=2, group='dev') in missing) == (lineless == 'a') and dict(index=2, group='child') not in missing
    # Nothing is left to project: the absent line map of dev is unavailable, not forgotten.
    assert cover.projections_current(tmp_path, config)


def test_cover_is_projected_again_for_records_an_earlier_tool_read_as_unavailable(tmp_path,monkeypatch):
    """The earlier rule needed `lines` on every row: a lineless `absent` left the group
    without a line map. Under the current rule survive is complete, so the completed
    cover stage has to notice the absent projection; it builds it without a test run."""
    config=fixture(tmp_path);config['runner']['workers']['survive']=1
    jobs=[];setup_worker(monkeypatch,jobs);lineless_absent(monkeypatch)
    with monkeypatch.context() as earlier:
        earlier_rule(earlier)
        survive.run(tmp_path,config);cover.run(tmp_path,config)
        assert not batch.stage_complete(tmp_path,config,'survive')
        assert cover.projections_current(tmp_path,config)  # nothing to project while the row is unavailable
    blank={int(r['index']):r for r in read_csv(tmp_path/'results/changed-lines.csv')}
    assert blank[2]['scope_dev_covered']=='' and read_json(tmp_path/'results/raw-coverage/2-dev.json')['coverage_status']=='missing'
    # After the upgrade: survive has nothing to measure and is skipped, cover is not current.
    assert batch.stage_complete(tmp_path,config,'survive') and cover.absent_projections(tmp_path,config)==[2,4,6]
    start=len(jobs);cover.run(tmp_path,config)
    assert len(jobs)==start
    coverage={int(r['index']):r for r in read_csv(tmp_path/'results/changed-lines.csv')}
    assert (coverage[2]['scope_dev_covered'],coverage[2]['scope_dev_covered_passing'])==('1','1')
    assert read_json(tmp_path/'results/raw-coverage/2-dev.json')['coverage_status']=='complete'
    # Index 5 failed to build: it stays listed as missing, and that is not an absent projection.
    assert read_json(tmp_path/'results/coverage-consistency.json')['missing']==[dict(index=5,group=g) for g in ('dev','child','o')]
    assert cover.projections_current(tmp_path,config)


def test_a_failed_build_is_not_an_absent_projection(tmp_path,monkeypatch):
    """A build that now fails can still hold the batch record of an earlier successful
    build. Cover does not project a failed build, so the gate must not ask for it."""
    config=fixture(tmp_path);config['runner']['workers']['survive']=1
    jobs=[];setup_worker(monkeypatch,jobs)
    survive.run(tmp_path,config);cover.run(tmp_path,config)
    assert cover.projections_current(tmp_path,config)
    write_json(tmp_path/'results/builds/4.json',dict(sha='4',build='fail'))
    for g in ('dev','child','o'):
        resolve_path(tmp_path/f'results/coverage/4-{g}-lines.csv').unlink()
    assert read_json(tmp_path/'results/raw/4-dev.json')['execution']=='batch'
    assert cover.absent_projections(tmp_path,config)==[]
    survive.run(tmp_path,config);cover.run(tmp_path,config)
    assert cover.projections_current(tmp_path,config)
    assert dict(index=4,group='dev') in read_json(tmp_path/'results/coverage-consistency.json')['missing']


def test_cover_projects_an_absent_line_map_the_changed_line_report_does_not_use(tmp_path,monkeypatch):
    """Batch survive publishes a line map at every evaluated index and an import of
    these results needs each of them, also with `coverage.changed_line: false`."""
    config=fixture(tmp_path);config['runner']['workers']['survive']=1;config['coverage']['changed_line']=False
    jobs=[];setup_worker(monkeypatch,jobs);lineless_absent(monkeypatch)
    with monkeypatch.context() as earlier:
        earlier_rule(earlier)
        survive.run(tmp_path,config);cover.run(tmp_path,config)
    assert read_json(tmp_path/'results/coverage-consistency.json')['missing']==[]
    assert read_json(tmp_path/'results/raw-coverage/2-dev.json')['status']=='coverage-missing'
    assert batch.stage_complete(tmp_path,config,'survive') and not cover.projections_current(tmp_path,config)
    start=len(jobs);cover.run(tmp_path,config)
    assert len(jobs)==start and cover.projections_current(tmp_path,config)
    for i in (2,4,6):
        assert read_json(tmp_path/f'results/raw-coverage/{i}-dev.json')['status']=='evaluated'
        assert result_exists(tmp_path/f'results/coverage/{i}-dev-lines.csv')


def test_empty_local_populations_still_measure_scope_universe(tmp_path,monkeypatch):
    config=fixture(tmp_path)
    write_json(tmp_path/'results/frozen-denominators.json', {g:[] for g in ('dev','child','o')})
    jobs=[];setup_worker(monkeypatch,jobs)
    survive.run(tmp_path,config);cover.run(tmp_path,config)
    assert {j['index'] for j in jobs}=={0,2,4,6}
    assert all(j['methods']==[] for j in jobs)
    lines=read_csv(tmp_path/'results/coverage/2-child-lines.csv')
    assert len(lines)==2 and all(r['covered']=='no' for r in lines)
    assert batch.stage_complete(tmp_path,config,'survive')


def test_batch_projection_memo_is_display_only(tmp_path, monkeypatch):
    from test_survival import progress
    from test_survival.progress_evidence import FileMemo
    config = fixture(tmp_path)
    setup_worker(monkeypatch, [])
    survive.run(tmp_path, config)
    paths = [tmp_path/f'results/raw/{i}-dev.json' for i in (1, 2)]
    reads = []
    def counted(path, default=None):
        if path in paths:
            reads.append(path)
        return read_json(path, default)
    monkeypatch.setattr(batch, 'read_json', counted)
    monkeypatch.setattr(progress, '_batch_projections', FileMemo())
    assert len(items(tmp_path, 'survive', config, {})[0]) == 7
    assert reads == paths
    reads.clear()
    assert len(items(tmp_path, 'survive', config, {})[0]) == 7
    assert not reads
    assert batch.stage_complete(tmp_path, config, 'survive')
    assert reads == paths
    reads.clear()
    write_json(paths[1], {}, compress=True)
    assert len(items(tmp_path, 'survive', config, {})[0]) == 6
    assert reads == paths[1:]


@pytest.mark.parametrize('damage', ['missing-lines', 'nonexecuting-repair', 'projection', 'identity'])
def test_batch_progress_matches_resume_and_is_read_only(tmp_path, monkeypatch, damage):
    from test_survival.progress import panel_items, describe
    from test_survival.io import resolve_path
    config = fixture(tmp_path); config['runner']['workers']['survive'] = 1
    jobs = []; setup_worker(monkeypatch, jobs)
    survive.run(tmp_path, config)
    path = tmp_path/'results/baseline-batches/2.json'
    raw = read_json(path)
    if damage == 'projection':
        resolve_path(tmp_path/'results/raw-derived/2-child.json').unlink()
    else:
        if damage == 'missing-lines':
            raw['methods'][0].pop('lines')
        elif damage == 'nonexecuting-repair':
            raw['methods'][0].update(lines=[], remeasured_state='compile-fail')
        else:
            raw['input_sha256'] = 'outdated'
        write_json(path, raw, compress=True)
    before = {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    before_jobs = len(jobs)
    assert not batch.stage_complete(tmp_path, config, 'survive')
    completed, total, unit = items(tmp_path, 'survive', config, {})
    assert total == 7 and unit == 'commits' and len(completed) < total
    if damage != 'identity':
        assert len(completed) == 6  # Death verdict still proves later dead omissions.
    assert panel_items(tmp_path, 'survive', config, {})[:3] == (completed, total, unit)
    assert f'{len(completed)}/7 commits' in describe(tmp_path, 'survive', config)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    assert len(jobs) == before_jobs
    survive.run(tmp_path, config)
    assert batch.stage_complete(tmp_path, config, 'survive')
    assert len(items(tmp_path, 'survive', config, {})[0]) == 7
    if damage == 'projection':
        assert len(jobs) == before_jobs
    elif damage != 'identity':
        assert [(j['index'], [t['method'] for t in j['methods']]) for j in jobs[before_jobs:]] == [(2, ['a'])]


def test_survive_remeasures_an_anchor_row_without_lines(tmp_path, monkeypatch):
    # A batch JVM fallback can leave an anchor row without lines. Index 0 is
    # survive's first index: the measurement is not reused or counted complete,
    # and only that row runs again.
    from test_survival.progress import panel_items
    config = fixture(tmp_path); config['runner']['workers']['survive'] = 1
    jobs = []; setup_worker(monkeypatch, jobs)
    survive.run(tmp_path, config)
    path = tmp_path/'results/baseline-batches/0.json'
    raw = read_json(path); lost = raw['methods'][0]; lost.pop('lines')
    write_json(path, raw, compress=True)
    assert not batch.stage_complete(tmp_path, config, 'survive')
    completed, total, _ = items(tmp_path, 'survive', config, {'status':'completed'})
    assert (len(completed), total) == (6, 7)
    assert panel_items(tmp_path, 'survive', config, {})[:3] == (completed, 7, 'commits')
    before = len(jobs)
    survive.run(tmp_path, config)
    assert [(j['index'], [(t['class'], t['method']) for t in j['methods']]) for j in jobs[before:]] == [(0, [(lost['class'], lost['method'])])]
    assert batch.stage_complete(tmp_path, config, 'survive')
    assert read_json(tmp_path/'results/raw-coverage/0-dev.json')['coverage_status'] == 'complete'


def test_a_method_failing_at_the_anchor_is_counted_at_t_and_not_followed(tmp_path, monkeypatch):
    """A method that does not pass at t is an outcome of generation: it is in the
    tests-at-t table and in no later count, although it still runs at every
    evaluated commit (the raw records keep every frozen method)."""
    config = fixture(tmp_path); config['runner']['workers']['survive'] = 1
    original = (tmp_path/'results/frozen-denominators.json').read_bytes()
    jobs = []; setup_worker(monkeypatch, jobs)
    worker = JavaMavenAdapter.worker
    def fail_b_at_anchor(self, job):
        raw = worker(self, job)
        if job['index'] == 0:
            for t in raw['methods']:
                if t['method'] == 'b': t.update(state='error', message='first line')
        return raw
    monkeypatch.setattr(JavaMavenAdapter, 'worker', fail_b_at_anchor)
    survive.run(tmp_path, config); cover.run(tmp_path, config)
    assert all(len(j['methods']) == 3 for j in jobs)
    assert [(r['group'], r['id'].rsplit('|',1)[-1], r['state']) for r in read_csv(tmp_path/'results/tests-at-t.csv')] == [
        ('dev','a','pass'), ('dev','b','error'), ('child','b','error'), ('o','c','pass')]
    followed = read_json(tmp_path/'results/passing-at-t.json')
    assert {g:[i.rsplit('|',1)[-1] for i in ids] for g, ids in followed.items()} == {'dev':['a'], 'child':[], 'o':['c']}
    rows = read_csv(tmp_path/'results/survival.csv')
    # b passes at index 2, where a fails: b is never alive, broken or recovered.
    assert [m['state'] for m in read_json(tmp_path/'results/raw/2-dev.json')['methods']] == ['fail', 'pass']
    assert [(r['dev_alive'], r['dev_broken'], r['dev_recovered']) for r in rows[:3]] == [('1','0','0'), ('1','0','0'), ('0','1','0')]
    assert {(r['child_alive'], r['child_broken'], r['child_recovered']) for r in rows} == {('0','0','0')}
    changes = [(r['index'], r['group'], r['id'].rsplit('|',1)[-1], r['change']) for r in read_csv(tmp_path/'results/state-changes.csv')]
    assert changes == [('2','dev','a','broke')]
    assert [(r['group'], r['id'].rsplit('|',1)[-1]) for r in read_csv(tmp_path/'results/test-outcomes.csv')] == [('dev','a'), ('o','c')]
    checks = read_json(tmp_path/'results/survival-consistency.json')
    assert checks['index_zero_from_anchor'] and checks['alive_within_denominator']
    assert checks['frozen'] == {'dev':2, 'child':1, 'o':1} and checks['passing_at_t'] == {'dev':1, 'child':0, 'o':1}
    assert (tmp_path/'results/frozen-denominators.json').read_bytes() == original
    assert read_json(tmp_path/'results/denominators.json') == {'dev':2, 'child':1, 'o':1}
    assert not (tmp_path/'results/control').exists() and not (tmp_path/'results/control-at-t.json').exists()
    assert read_json(tmp_path/'results/raw/0-dev.json')['phase'] == 'A'
    # Coverage of a group is the lines of the methods followed from t: b's line
    # is in no group, and the raw record keeps the lines of both methods.
    assert [m.get('lines') for m in read_json(tmp_path/'results/raw/2-dev.json')['methods']] == [[['src/main/java/A.java', 1]], [['src/main/java/A.java', 2]]]
    lines = {g:{i:[(r['line'], r['covered'], r['covered_passing']) for r in read_csv(tmp_path/f'results/coverage/{i}-{g}-lines.csv')]
               for i in (0, 2)} for g in ('dev', 'child')}
    assert lines['dev'] == {0:[('1','yes','yes'), ('2','no','no')], 2:[('1','yes','no'), ('2','no','no')]}
    assert lines['child'] == {i:[('1','no','no'), ('2','no','no')] for i in (0, 2)}
    # The saved counts are over the methods passing at t for every reader, with
    # experiment.yaml beside the results and without it.
    from test_survival import summary
    from test_survival.dashboard.build import unified
    import yaml
    def readers():
        table = [sorted(line.split() for line in summary.show(tmp_path, stage).splitlines() if line.split()[:1] in (['dev'], ['child'], ['o']))
                 for stage in ('survive', 'report')]
        return table, unified(tmp_path)['denominators']
    last = rows[-1]
    expected = ([[['child', '0', '0'], ['dev', '1', last['dev_alive']], ['o', '1', last['o_alive']]]]*2, {'dev':1, 'child':0, 'o':1})
    assert not (tmp_path/'experiment.yaml').exists() and readers() == expected
    (tmp_path/'experiment.yaml').write_text(yaml.safe_dump(dict(name='batch', anchor='t', project={'repo':str(tmp_path)})))
    assert readers() == expected
    (tmp_path/'experiment.yaml').unlink()
    # Saved results that kept the passing methods and not the frozen population.
    (tmp_path/'results/frozen-denominators.json').rename(tmp_path/'frozen.json')
    assert readers() == expected
    (tmp_path/'frozen.json').rename(tmp_path/'results/frozen-denominators.json')
    # Results aggregated before this rule have no such file: their counts are over every frozen method.
    (tmp_path/'results/passing-at-t.json').unlink()
    assert readers()[1] == {'dev':2, 'child':1, 'o':1}


def test_the_methods_passing_at_t_are_of_the_population_survive_ran(tmp_path):
    """The saved counts stay with the saved curve. For a stage they are the group
    only while the frozen population is the one survive aggregated."""
    from test_survival.denominators import denominator_counts, followed_population, passing_at_t, population_digest
    frozen = {'dev':[dict(id='a', file='T.java'), dict(id='b', file='T.java')], 'o':[dict(id='c', file='G.java')]}
    write_json(tmp_path/'results/frozen-denominators.json', frozen)
    write_json(tmp_path/'results/passing-at-t.json', {'dev':['a'], 'o':['c']})
    write_json(tmp_path/'results/survival-consistency.json', dict(frozen_sha256=population_digest(frozen)))
    assert {g:[t['id'] for t in rows] for g, rows in passing_at_t(tmp_path).items()} == {'dev':['a'], 'o':['c']}
    # generate fixes another population of o: until survive has run it, no stage
    # follows the passing methods of the tests before, also of the group left as it was.
    write_json(tmp_path/'results/frozen-denominators.json', dict(frozen, o=[dict(id='c', file='G.java'), dict(id='d', file='G.java')]))
    assert passing_at_t(tmp_path) is None and passing_at_t(tmp_path, default={}) == {}
    with pytest.raises(RuntimeError, match='run the survive stage first'):
        followed_population(tmp_path)
    # The saved curve keeps the denominators it was aggregated with.
    assert denominator_counts(tmp_path) == {'dev':1, 'o':1}


def test_status_labels_counts_of_the_removed_cumulative_rule(tmp_path):
    from test_survival.io import write_csv
    from test_survival.pipeline import status
    config = validate(dict(name='old', anchor='t', project={'repo':str(tmp_path)}))
    write_csv(tmp_path/'results/survival.csv', [dict(index=0, dev_alive=3, dev_lost=0)], ['index','dev_alive','dev_lost'])
    text = status(tmp_path, config)
    assert 'cumulative rule' in text and 'dev=3' in text and 'Passing at the last index' not in text
    write_csv(tmp_path/'results/survival.csv', [dict(index=0, dev_alive=3, dev_broken=0)], ['index','dev_alive','dev_broken'])
    assert 'Passing at the last index: dev=3' in status(tmp_path, config)


@pytest.mark.parametrize('checkpoint', ['fresh', 'prepared', 'scoped'])
def test_batch_status_before_screening(tmp_path, monkeypatch, capsys, checkpoint):
    import yaml
    from test_survival.cli import main
    from test_survival.pipeline import status
    from test_survival.progress import snapshot
    if checkpoint == 'fresh':
        config = validate(dict(name='pending', anchor='t', project={'repo':str(tmp_path)},
                               survival={'execution':'batch'}))
    else:
        config = fixture(tmp_path)
        (tmp_path/'results/frozen-denominators.json').unlink()
        if checkpoint == 'prepared':
            (tmp_path/'population/scope.json').unlink()
    (tmp_path/'experiment.yaml').write_text(yaml.safe_dump(config))
    monkeypatch.setattr(JavaMavenAdapter, 'worker', lambda *_: pytest.fail('status launched a worker'))
    text = status(tmp_path, config)
    assert all(f'{stage:10} pending' in text for stage in STAGES)
    for stage in STAGES:
        assert snapshot(tmp_path, stage, config)['status'] == 'pending'
    assert not batch.stage_complete(tmp_path, config, 'survive')
    assert main(['status', str(tmp_path), '--no-panel']) == 0
    assert 'survive    pending' in capsys.readouterr().out


@pytest.mark.parametrize('missing', ['results/frozen-denominators.json', 'population/scope.json',
                                   'results/anchor.json', 'results/commits.csv', 'results/commit-paths.json'])
def test_batch_audit_waits_for_prerequisites(tmp_path, monkeypatch, missing):
    config = fixture(tmp_path)
    (tmp_path/missing).unlink()
    monkeypatch.setattr(batch, 'Measurements', lambda *_: pytest.fail('audit constructed measurements without its inputs'))
    assert batch.completed_items(tmp_path, config, 'survive') == ([], None)
    assert not batch.stage_complete(tmp_path, config, 'survive')


@pytest.mark.parametrize('summary_present', [False, True])
@pytest.mark.parametrize('deny_writes', [False, True])
def test_batch_audits_are_read_only(tmp_path, monkeypatch, summary_present, deny_writes):
    import os
    from test_survival.pipeline import status
    from test_survival.progress import snapshot, describe
    config = fixture(tmp_path)
    candidate = 'generated/o/round1/sources/A/ZSL/Rejected.java'
    (tmp_path/candidate).write_text('class Rejected {}')
    write_json(tmp_path/'generated/o/round1/validation/0.json', {'file':candidate, 'methods':[]})
    jobs = []; setup_worker(monkeypatch, jobs)
    survive.run(tmp_path, config)
    summary = tmp_path/'results/policy/excluded-sources.json'
    assert read_json(summary) == {'o/t':{'kept':1, 'rejected':1, 'scratch':0}}
    assert all(j['excluded_files'] == [candidate] for j in jobs)
    if not summary_present:
        summary.unlink()
    def tree():
        return {p:(p.stat().st_ino, p.stat().st_mtime_ns, p.stat().st_ctime_ns,
                   p.read_bytes() if p.is_file() else None) for p in tmp_path.rglob('*')}
    before = tree()
    attempts = []
    original = os.open
    def read_only(path, flags, *args, **kwargs):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            attempts.append(path)
            raise PermissionError('read-only experiment')
        return original(path, flags, *args, **kwargs)
    if deny_writes:
        monkeypatch.setattr(os, 'open', read_only)
    monkeypatch.setattr(batch, 'measurement_session', lambda *_: pytest.fail('audit opened a measurement session'))
    assert batch.stage_complete(tmp_path, config, 'survive')
    assert len(items(tmp_path, 'survive', config, {})[0]) == 7
    assert snapshot(tmp_path, 'survive', config)['done'] == 7
    assert '7/7 commits' in describe(tmp_path, 'survive', config)
    assert '7/7 commits' in status(tmp_path, config)
    assert not attempts
    assert tree() == before  # Include inode/timestamps: rewriting identical bytes is a mutation.


def test_batch_summary_excludes_unevaluated_rows_even_with_observations(tmp_path,monkeypatch):
    from test_survival.report.consistency import build
    config=fixture(tmp_path);setup_worker(monkeypatch,[])
    survive.run(tmp_path,config);cover.run(tmp_path,config)
    original=build(tmp_path,config)
    for index in (1,3,5):
        for group,folder in [('dev','raw'),('child','raw-derived'),('o','raw')]:
            path=tmp_path/f'results/{folder}/{index}-{group}.json'
            write_json(path,dict(status='skipped-untouched',methods=[dict(id='stale',state='pass',selection_action='executed')]),compress=True)
    summary=build(tmp_path,config)
    assert summary['selection_totals']==original['selection_totals']
    assert summary['selection_anchor']==original['selection_anchor']


@pytest.mark.java_integration
def test_production_worker_includes_new_package_and_excludes_generated(tmp_path, java_environment):
    """Run both universes on the same bytecode, including an exercised generated parser."""
    from pathlib import Path
    image, libs = java_environment
    package = Path(__file__).parents[1]/'src/test_survival'
    script = r"""
from pathlib import Path
import json, subprocess, sys, time
sys.path.insert(0, '/package')
from adapters import java_worker as w, policy_coverage
exp = Path('/out')
w.EXP = w.SHARED = exp
w.HELPERS = Path('/package/adapters/java')
w.JVM = dict(javac='256m', jacoco='256m', launcher='256m')
w.TIMEOUTS = dict(compile=60, test_class=60)
(exp/'work').mkdir()
(exp/'work/libs').symlink_to('/libs')
sources = {
    'src/main/java/p/Anchor.java': 'package p; public class Anchor { public static int value() { return 1; } }',
    'src/main/java/unconventional/Added.java': 'package newpkg; public class Added { public static int value() { return Nested.value(); } static class Nested { static int value() { return 2; } } }',
    'src/main/java/newpkg/Unused.java': 'package newpkg; public class Unused { int neverCalled() { return 0; } }',
    'target/generated-sources/javacc/parser/Parser.java': 'package parser; public class Parser { public static int value() { return 3; } }',
}
for name, code in sources.items():
    path = exp/name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code)
classes = exp/'target/classes'
classes.mkdir(parents=True)
subprocess.run(['javac','-g','-d',str(classes),*[str(exp/n) for n in sources]], check=True)
subprocess.run(['javac','-g:lines','-d',str(classes),str(exp/'src/main/java/newpkg/Unused.java')], check=True)
records = json.loads((w.HELPERS/'classpath-artifacts.json').read_text())
cp = ':'.join([str(classes), *['/libs/'+n for n in w.runner_test_jars(records)]])
w.classpath = lambda _: (exp, cp)
w.jacoco_version = lambda _: '0.8.14'
root = exp/'tests'
root.mkdir()
(root/'T.java').write_text('class T { @org.junit.jupiter.api.Test void works() { org.junit.jupiter.api.Assertions.assertEquals(6, p.Anchor.value()+newpkg.Added.value()+parser.Parser.value()); } }')
method = dict(id='t', file='tests/T.java', file_hash='h', source_root='tests', **{'class':'T'}, method='works')
scope = ['src/main/java/p/Anchor.java']
production = sorted(n for n in sources if n.startswith('src/main/java/'))
times = []
for name, files in [('scope', scope), ('production', production)]:
    started = time.monotonic()
    policy_coverage.run(w, dict(index=1, sha='fixture', methods=[method], survival=True, scope_universe=True,
        scope_files=files, scope_classes=['p.Anchor'], coverage_universe=name, work=name, output=name+'.json'))
    times.append(time.monotonic()-started)
    result = json.loads((exp/(name+'.json')).read_text())
    assert result['methods'][0]['state'] == 'pass', result
    assert {f for f,n in result['universe']} == set(files)
    assert {f for f,n in result['methods'][0]['lines']} == set(files)-{'src/main/java/newpkg/Unused.java'}
(exp/'timings.json').write_text(json.dumps(times))
for members, work in [([method], 'pool'), ([], 'empty')]:
    policy_coverage.run(w, dict(index=0, sha='fixture', methods=members, candidate_suite=True,
        coverage_universe='production', scope_files=production, work=work, output=work+'.json'))
    result = json.loads((exp/(work+'.json')).read_text())
    assert {f for f,n in result['universe']} == set(production)
    assert len(result['methods']) == len(members)
    if members:
        assert result['methods'][0]['state'] == 'pass'
        assert {f for f,n in result['methods'][0]['lines']} == set(production)-{'src/main/java/newpkg/Unused.java'}
"""
    subprocess.run(['docker', 'run', '--rm', '--network', 'none', '-v', f'{package}:/package:ro',
                    '-v', f'{libs}:/libs:ro', '-v', f'{tmp_path}:/out', image, 'python3', '-c', script],
                   check=True, timeout=180)


@pytest.mark.java_integration
def test_snapshot_compiler_drains_late_diagnostics(java_environment):
    from pathlib import Path

    image, _ = java_environment
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([
        'docker', 'run', '--rm', '--network', 'none',
        '-v', f'{root}/src/test_survival/adapters/java:/helpers:ro',
        '-v', f'{root}/tests/fixtures:/fixtures:ro', image, 'sh', '-ec',
        'javac -d /tmp /helpers/SnapshotCompiler.java /fixtures/LateDiagnostics.java && java -cp /tmp LateDiagnostics',
    ], capture_output=True, check=True)
    assert result.stderr == b'first\nwarning\nlast\n'
    assert result.stdout == b'\tZmlyc3Q=\n\tbGFzdA==\n'


@pytest.mark.java_integration
def test_snapshot_helpers_start_beside_the_runners_jvm_options(java_environment, tmp_path):
    """A runner may give every JVM a collector or JIT settings of its own; the helpers and test JVMs start either way."""
    from pathlib import Path

    image, _ = java_environment
    root = Path(__file__).resolve().parents[1]
    script = r"""
import os, subprocess, sys
from pathlib import Path
sys.path.insert(0, '/package')
from adapters.snapshot_compile import EXTERNAL_JVM_OPTIONS, helper_jvm, test_jvm
subprocess.run(['javac', '-d', '/tmp/helpers', '/helpers/SnapshotCompiler.java', '/helpers/SourceInventory.java'], check=True)
source = Path('/tmp/src/T.java'); source.parent.mkdir(); source.write_text('class T { int one() { return 1; } public static void main(String[] a) { System.out.println(new T().one()); } }\n')
Path('/tmp/args').write_text(str(source)+'\n')
Path('/tmp/runner.args').write_text('-XX:+UseG1GC\n-XX:TieredStopAtLevel=4\n')
Path('/tmp/vm.options').write_text('-XX:+UseParallelGC\n')
Path('/tmp/runner dir').mkdir(exist_ok=True)
Path('/tmp/runner dir/runner.args').write_text('-XX:+UseG1GC\n')
cases = [{}, {'JAVA_TOOL_OPTIONS': '-XX:+UseG1GC'}, {'_JAVA_OPTIONS': '-XX:+UseParallelGC'},
         {'JDK_JAVA_OPTIONS': '-XX:+UseG1GC -XX:TieredStopAtLevel=4'}, {'_JAVA_OPTIONS': '-XX:-TieredCompilation'},
         {'JDK_JAVA_OPTIONS': '@/tmp/runner.args'}, {'JAVA_TOOL_OPTIONS': '-XX:VMOptionsFile=/tmp/vm.options'},
         {'JDK_JAVA_OPTIONS': '"@/tmp/runner dir/runner.args"'}, {'JAVA_TOOL_OPTIONS': '-XX:+Use"G1"GC'}]
classes = []
for number, case in enumerate(cases):
    for name in EXTERNAL_JVM_OPTIONS:
        os.environ.pop(name, None)
    os.environ.update(case)
    out = Path(f'/tmp/out/{number}')
    compiled = subprocess.run(['java', '-Xmx256m', *helper_jvm(), '-cp', '/tmp/helpers', 'SnapshotCompiler', '/tmp/args',
                               f'/tmp/errors-{number}.tsv', '-cp', '/tmp', '-sourcepath', '/tmp/src', '-d', str(out)])
    listed = subprocess.run(['java', '-Xmx256m', *helper_jvm(), '-cp', '/tmp/helpers', 'SourceInventory', '/tmp/src', 'auto'],
                            capture_output=True)
    assert compiled.returncode == 0 and listed.returncode == 0, (case, helper_jvm(), listed.stderr)
    # A batch's test JVMs take their own option; here one runs the class just compiled.
    ran = subprocess.run(['java', '-Xmx256m', *test_jvm(), '-cp', str(out), 'T'], capture_output=True)
    assert ran.returncode == 0 and ran.stdout == b'1\n', (case, test_jvm(), ran.stderr)
    classes.append(((out/'T.class').read_bytes(), listed.stdout))
assert all(entry == classes[0] for entry in classes)
print('started', len(classes))
"""
    result = subprocess.run(['docker', 'run', '--rm', '--network', 'none',
                             '-v', f'{root}/src/test_survival:/package:ro',
                             '-v', f'{root}/src/test_survival/adapters/java:/helpers:ro',
                             image, 'python3', '-c', script], capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == 'started 9'
