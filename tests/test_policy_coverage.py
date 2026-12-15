"""Bounded coverage launch contracts; fake JVMs, no experiments."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_policy import baseline, test_test
from test_survival.adapters import policy_coverage
from test_survival.config import ConfigError, runner_inputs, stage_hash
from test_survival.io import read_csv, read_json, write_csv, write_json
from test_survival.policy.baseline import Baseline
from test_survival.policy.pipeline import Steps
from test_survival.policy.plan import build_plan


@pytest.mark.parametrize('classes,expected', [
    (['com.networknt.schema.JsonSchema', 'com.networknt.schema.Validator$Inner'], 'com.networknt.schema.*'),
    (['org.example.B', 'com.networknt.schema.A', 'org.example.C'], 'com.networknt.schema.*:org.example.*'),
    (['Production'], 'Production:Production$*'),
    ([], ''),
])
def test_includes_pattern(classes, expected):
    assert policy_coverage.includes_pattern(classes) == expected


@pytest.mark.parametrize('failure', [None, 'exit', 'timeout'])
@pytest.mark.parametrize('override', [None, '2g', '3g'])
@pytest.mark.parametrize('alone_failure', [None, 'exit', 'timeout'])
def test_chunks_preserve_successful_coverage_and_limit_fallback(tmp_path, monkeypatch, failure, override, alone_failure):
    monkeypatch.delenv('SURVIVAL_JVM_TEST_TIERS', raising=False)
    if override:
        monkeypatch.setenv('SURVIVAL_JVM_JACOCO', override)
    else:
        monkeypatch.delenv('SURVIVAL_JVM_JACOCO', raising=False)
    monkeypatch.setattr(policy_coverage, 'filtered_roots', lambda exp, methods, *args: methods)
    monkeypatch.setattr(policy_coverage, 'compile_snapshot', lambda *a, **kw: (tmp_path/'classes', {'exit_code':0}))
    monkeypatch.setattr(policy_coverage, 'test_source_files', lambda *a, **kw: set())
    tests = [dict(id=str(i), file=f'pool/{i}/Test.java', source_root=f'pool/{i}', file_hash=str(i),
                  execution_hash=str(i), **{'class':'Test'}, method='works', lines=[['stale.java', 999]]) for i in range(18)]
    calls = []; fallback = []
    def execute(command, cwd, log, timeout):
        if 'PerTestCoverage' not in command:
            return dict(exit_code=0)
        rows = Path(command[-1]).read_text().splitlines()
        calls.append((command, rows, timeout))
        # The second chunk fails; run alone, the fourth of its files fails again.
        failed = (len(calls) == 2 and failure) or (len(calls) == 6 and failure and alone_failure)
        kind = failure if len(calls) == 2 else alone_failure
        # Even a failed JVM can leave partial dumps. They must be discarded.
        for row in rows:
            output, _, _, *_ = row.split('\t')
            output = Path(output); output.mkdir(parents=True)
            (output/'tests.tsv').write_text('0\tTest\tworks\tSUCCESSFUL\t\n1\tTest\tworks\tSUCCESSFUL\t\n')
            (output/'0.tsv').write_text('src/main/java/p/Production.java\t1\ttrue\noutside.java\t7\ttrue\n')
            (output/'1.tsv').write_text('src/main/java/p/Production.java\t2\ttrue\n')
        return dict(exit_code=1 if failed and kind == 'exit' else 0,
                    timeout=bool(failed and kind == 'timeout'), log=str(log.relative_to(tmp_path)))
    def run_file(index, group, filename, members, part, **kwargs):
        fallback.extend(t['id'] for t in members)
        assert kwargs == dict(retry=False, environment_retry=False, alone=True)
        return dict(methods=[dict(t, state='pass') for t in members])
    w = SimpleNamespace(EXP=tmp_path, HELPERS=tmp_path, JVM={'jacoco':'1g'},
                        TIMEOUTS={'compile':30, 'test_class':10}, classpath=lambda _: (tmp_path, ''),
                        jacoco_version=lambda _: '0.8.14', execute=execute, run_file=run_file, write_json=write_json)
    policy_coverage.run(w, dict(index=107, sha='sha', methods=tests, survival=True, work='work/job', output='result.json',
                                scope_files=['src/main/java/p/Production.java'], scope_classes=['p.Production']))
    result = read_json(tmp_path/'result.json')
    heap = override or '1g'
    alone = 8 if failure else 0
    assert [len(rows) for _, rows, _ in calls] == [8, 8, *[1]*alone, 2]
    assert [timeout for _, _, timeout in calls] == [80, 80, *[10]*alone, 20]
    # Each file of the failed chunk runs again alone, with twice the heap.
    assert ['-Xmx'+heap in command for command, _, _ in calls] == [True, True, *[False]*alone, True]
    assert all('-Xmx'+policy_coverage.scaled_heap(heap) in command for command, _, _ in calls[2:2+alone])
    assert [rows[0].split('\t')[0] for _, rows, _ in calls[2:2+alone]] == [str(tmp_path/f'work/job/{i}/dumps') for i in range(8, 8+alone)]
    # The default profile launches as it always did.
    assert not any(a.startswith('-XX:') for command, _, _ in calls for a in command)
    assert {next(a for a in command if a.startswith('-javaagent:')) for command, _, _ in calls} == {
        f'-javaagent:{tmp_path}/work/libs/org.jacoco.agent-0.8.14-runtime.jar=output=none,dumponexit=false,includes=p.*'}
    lost = ['11'] if failure and alone_failure else []
    assert result['coverage_status'] == ('missing' if lost else 'complete')
    assert result['coverage_reason'] == ('batch JVM failed or timed out' if lost else '')
    assert fallback == lost
    assert len(result['methods']) == 18
    for t in result['methods']:
        if t['id'] in fallback:
            assert 'lines' not in t
        else:
            # A file measured again alone keeps only its own dump, not the failed JVM's.
            assert t['lines'] == [['src/main/java/p/Production.java', 1], ['src/main/java/p/Production.java', 2]]
    assert result['universe'] == [['src/main/java/p/Production.java', 1], ['src/main/java/p/Production.java', 2]]
    assert result['jvm'] == dict(configured='1g', effective=heap,
                                 environment={'SURVIVAL_JVM_JACOCO':override} if override else {})
    assert read_json(tmp_path/'work/job/coverage-jvm.json')['jvm'] == result['jvm']
    assert w.JVM == {'jacoco':'1g'}
    assert [r['groups'] for r in result['runs']] == [8, 8, *[1]*alone, 2]
    assert [r.get('retry') for r in result['runs']] == [None, None, *['alone']*alone, None]
    assert [r.get('heap') for r in result['runs']] == [None, None, *[policy_coverage.scaled_heap(heap)]*alone, None]


@pytest.mark.parametrize('heap,expected', [('1g', '2g'), ('2g', '4g'), ('3G', '6G'), ('1536m', '3072m'), ('1048576k', '2097152k'),
                                           ('2147483648', '4294967296'), ('', ''), ('2.5g', '2.5g')])
def test_scaled_heap(heap, expected):
    assert policy_coverage.scaled_heap(heap) == expected


def test_a_failed_chunk_outside_survival_still_stops_the_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(policy_coverage, 'compile_snapshot', lambda *a, **kw: (tmp_path/'classes', {'exit_code':0}))
    monkeypatch.setattr(policy_coverage, 'test_source_files', lambda *a, **kw: set())
    tests = [dict(id=str(i), file=f'pool/{i}/Test.java', source_root=f'pool/{i}', file_hash=str(i),
                  execution_hash=str(i), **{'class':'Test'}, method='works') for i in range(3)]
    launches = []
    def execute(command, cwd, log, timeout):
        if 'PerTestCoverage' not in command:
            return dict(exit_code=0)
        launches.append(command)
        return dict(exit_code=1, log=str(log.relative_to(tmp_path)))
    w = SimpleNamespace(EXP=tmp_path, HELPERS=tmp_path, JVM={'jacoco':'1g'},
                        TIMEOUTS={'compile':30, 'test_class':10}, classpath=lambda _: (tmp_path, ''),
                        jacoco_version=lambda _: '0.8.14', execute=execute, run_file=None, write_json=write_json)
    with pytest.raises(RuntimeError, match='Per-test coverage JVM failed'):
        policy_coverage.run(w, dict(index=1, sha='sha', methods=tests, work='work/job', output='result.json'))
    assert len(launches) == 1


def test_heap_override_is_forwarded_and_recorded_without_hash_changes(baseline, monkeypatch):
    from test_survival.adapters.java_maven import JavaMavenAdapter
    exp, config, _ = baseline
    b = Baseline(exp, config); plan = build_plan(b)
    adapter = JavaMavenAdapter(exp, b.execution_config)
    before = deepcopy(b.execution_config)
    hashes = lambda: ([stage_hash(b.execution_config, stage) for stage in
                       ('prepare', 'scope', 'generate', 'screen', 'control', 'survive', 'cover')],
                      Steps(b, plan).digest, adapter.build_fingerprint('sha'),
                      deepcopy(runner_inputs(b.execution_config['runner'])), adapter.provenance())
    monkeypatch.delenv('SURVIVAL_JVM_JACOCO', raising=False)
    original_hashes = hashes()
    calls = []
    def execute(command, *args):
        calls.append(command)
        return dict(exit_code=0)
    monkeypatch.setattr(adapter.runner, 'execute', execute)
    monkeypatch.setattr(adapter, 'build', lambda *args: {'build':'ok'})
    for override in (None, '2g', '3g'):
        if override:
            monkeypatch.setenv('SURVIVAL_JVM_JACOCO', override)
        adapter.worker(dict(action='policy-survive', index=1, sha='sha1', methods=[], work='work/heap'))
        evidence = read_json(exp/'work/heap-job.json')
        assert evidence['jvm'] == before['runner']['jvm']
        assert evidence.get('coverage_environment', {}) == ({'SURVIVAL_JVM_JACOCO':override} if override else {})
        assert calls[-1][:2] == (['env', 'SURVIVAL_JVM_JACOCO='+override] if override else ['python3', str(Path(policy_coverage.__file__).with_name('java_worker.py'))])
        assert hashes() == original_hashes
        assert b.execution_config == before
    # The JIT profile reaches survival batches only, in their job. No
    # stage, build or provenance hash sees it (generation, screening and builds
    # are shared); batch rows and the policy digest, which key what those JVMs
    # measure, do.
    monkeypatch.setenv('SURVIVAL_JVM_TEST_TIERS', 'first')
    adapter.worker(dict(action='policy-survive', index=1, sha='sha1', methods=[], work='work/heap'))
    evidence = read_json(exp/'work/heap-job.json')
    assert evidence['test_jvm_tiers'] == 'first' and evidence['coverage_environment'] == {'SURVIVAL_JVM_JACOCO':'3g'}
    assert calls[-1][:2] == ['env', 'SURVIVAL_JVM_JACOCO=3g']
    adapter.worker(dict(action='policy-cover', index=1, sha='sha1', methods=[], work='work/heap'))
    assert 'test_jvm_tiers' not in read_json(exp/'work/heap-job.json')
    stages, policy, *rest = hashes()
    assert [stages, *rest] == [original_hashes[0], *original_hashes[2:]] and b.execution_config == before
    assert policy != original_hashes[1]
    monkeypatch.setenv('SURVIVAL_JVM_TEST_TIERS', 'default')
    assert hashes() == original_hashes
    adapter.worker(dict(action='policy-survive', index=1, sha='sha1', methods=[], work='work/heap'))
    assert 'test_jvm_tiers' not in read_json(exp/'work/heap-job.json')
    monkeypatch.setenv('SURVIVAL_JVM_TEST_TIERS', 'fast')
    with pytest.raises(ConfigError, match='SURVIVAL_JVM_TEST_TIERS: allowed values: default, first'):
        adapter.worker(dict(action='policy-survive', index=1, sha='sha1', methods=[], work='work/heap'))


def test_only_failed_groups_appear_in_missing_csv(baseline, monkeypatch):
    from test_survival.policy import execute, cover
    exp, config, root = baseline
    b = Baseline(exp, config); b.groups = ['good', 'bad']; b.dev = {}
    b.execution_config['runner']['workers']['survive'] = 1
    b.options['set'] = [dict(name='reset', trigger='release', action='reset')]
    plan = dict(points=[dict(group=g, index=1, trigger='release') for g in b.groups],
                pools=[dict(group=g, index=1) for g in b.groups])
    monkeypatch.setattr(execute, 'baseline_tests', lambda _: {g:[] for g in b.groups})
    monkeypatch.setattr(b, 'raw', lambda *a: {'methods':[]})
    monkeypatch.setattr(execute.JavaMavenAdapter, 'build', lambda *a: {'build':'ok'})
    monkeypatch.setattr(execute.JavaMavenAdapter, 'setup_runner', lambda *a: None)
    launches = []
    def worker(self, job):
        assert job['scope_classes'] == ['A']  # Read from population/scope.json.
        launches.append(job['index'])
        return dict(coverage_status='missing', coverage_reason='batch JVM failed or timed out',
                    methods=[dict(t, state='pass', lines=[['src/main/java/A.java', 1]]) if t['id']=='good'
                             else dict(t, state='fail') for t in job['methods']])
    monkeypatch.setattr(execute.JavaMavenAdapter, 'worker', worker)
    pools = {(g,1):[test_test(g)] for g in b.groups}
    execute.survive(b, plan, pools, Steps(b, plan))
    # One launch per index (the pool at its own regeneration commit, then 2 and 3);
    # the policy's reads of a lineless record never relaunch it.
    assert sorted(launches) == [1, 2, 3]
    out = exp/'results/policy/reset'
    # `bad` fails at every index and is executed again at each one.
    expected = [dict(index=str(i), sha=b.by_index[i]['sha'], group='bad', reason='batch JVM failed or timed out') for i in (1,2,3)]
    assert read_csv(out/'coverage-missing.csv') == expected
    # A resume retries a method without lines once per run, not once per read.
    execute.survive(b, plan, pools, Steps(b, plan))
    assert sorted(launches) == [1, 1, 2, 2, 3, 3]
    assert read_csv(out/'coverage-missing.csv') == expected
    rows = [dict(index=i, sha=b.by_index[i]['sha'], date='date', subject='change', scope_executable=1) for i in (2,3)]
    write_csv(root/'results/changed-lines.csv', rows, list(rows[0]))
    for i in (2,3):
        write_json(root/f'results/changes/{i}.json', dict(post_image={'src/main/java/A.java':[1]}))
    cover.run(b, None)
    assert read_csv(out/'coverage-missing.csv') == expected
    rows = read_csv(out/'coverage-commits.csv')
    assert all(r['good_covered']=='1' for r in rows)
    assert [r['bad_covered'] for r in rows] == ['', '']
    assert all(r['good_covered_passing']=='1' for r in rows)


def test_transient_coverage_failure_is_cleared_after_a_successful_measurement(baseline, monkeypatch):
    from test_survival.policy import execute, cover
    exp, config, root = baseline
    b = Baseline(exp, config); b.groups = ['g']; b.dev = {}
    b.options['set'] = [dict(name='reset', trigger='release', action='reset')]
    plan = dict(points=[dict(group='g', index=1, trigger='release')], pools=[dict(group='g', index=1)])
    monkeypatch.setattr(execute, 'baseline_tests', lambda _: {'g':[]})
    monkeypatch.setattr(b, 'raw', lambda *a: {'methods':[]})
    monkeypatch.setattr(execute.JavaMavenAdapter, 'build', lambda *a: {'build':'ok'})
    monkeypatch.setattr(execute.JavaMavenAdapter, 'setup_runner', lambda *a: None)
    seen = []
    def worker(self, job):
        first = job['index'] not in seen; seen.append(job['index'])
        if first:  # the coverage JVM dies once at every index (memory), survival kept by the fallback
            return dict(coverage_status='missing', coverage_reason='batch JVM failed or timed out',
                        methods=[dict(t, state='pass') for t in job['methods']])
        return dict(coverage_status='complete', methods=[dict(t, state='pass', lines=[['src/main/java/A.java', 1]]) for t in job['methods']])
    monkeypatch.setattr(execute.JavaMavenAdapter, 'worker', worker)
    pools = {('g',1):[test_test('g')] }
    execute.survive(b, plan, pools, Steps(b, plan))
    out = exp/'results/policy/reset'
    assert [r['index'] for r in read_csv(out/'coverage-missing.csv')] == ['1', '2', '3']
    execute.survive(b, plan, pools, Steps(b, plan))  # the resume measures each lineless record again, successfully
    assert read_csv(out/'coverage-missing.csv') == []
    assert sorted(seen) == [1, 1, 2, 2, 3, 3]
    rows = [dict(index=i, sha=b.by_index[i]['sha'], date='date', subject='change', scope_executable=1) for i in (2,3)]
    write_csv(root/'results/changed-lines.csv', rows, list(rows[0]))
    for i in (2,3):
        write_json(root/f'results/changes/{i}.json', dict(post_image={'src/main/java/A.java':[1]}))
    cover.run(b, None)
    assert [r['g_covered'] for r in read_csv(out/'coverage-commits.csv')] == ['1', '1']


def test_candidate_scope_batches_select_only_candidates_with_bounded_groups(tmp_path,monkeypatch):
    monkeypatch.setattr(policy_coverage,'compile_snapshot',lambda *a,**kw:(tmp_path/'classes',dict(exit_code=0)))
    methods=[dict(id=str(i),file='src/Tests.java',source_root='src',file_hash='hash',
                  **{'class':'Tests'},method=f't{i}') for i in range(600)]
    calls=[]
    def execute(command,cwd,log,timeout):
        if 'PerTestCoverage' not in command:return dict(exit_code=0)
        manifest=Path(command[-1]).read_text().splitlines();calls.append(manifest)
        assert '-Dsurvival.coverage.isolateMethods=true' in command
        assert [len(Path(row.split('\t')[2]).read_text().splitlines()) for row in manifest] in ([64],[24])
        for row in manifest:
            output,_,selectors,*_=row.split('\t');output=Path(output);output.mkdir(parents=True)
            selected=[line.split('\t') for line in Path(selectors).read_text().splitlines()]
            assert all(len(pair)==2 for pair in selected), 'Class selection would execute excluded methods'
            (output/'tests.tsv').write_text(''.join(f'{i}\t{cls}\t{name}\tSUCCESSFUL\t\n' for i,(cls,name) in enumerate(selected)))
            for i in range(len(selected)):(output/f'{i}.tsv').write_text('src/main/java/A.java\t1\ttrue\n')
        return dict(exit_code=0,seconds=1)
    w=SimpleNamespace(EXP=tmp_path,HELPERS=tmp_path,JVM=dict(jacoco='1g'),TIMEOUTS=dict(compile=30,test_class=1),
        classpath=lambda _:(tmp_path,''),jacoco_version=lambda _:'0.8.14',execute=execute,write_json=write_json)
    policy_coverage.run(w,dict(index=0,sha='t',methods=methods,candidate_suite=True,work='work/coverage',output='result.json'))
    # 600 candidates in groups of 64, one group per JVM: nine full JVMs and one of 24
    assert len(calls)==10 and sorted(len(Path(r[0].split('\t')[2]).read_text().splitlines()) for r in calls)==[24]+[64]*9
    assert len(read_json(tmp_path/'result.json')['methods'])==600


def root_job(exp):
    """Two groups per one-file root, ordered independently of the filesystem."""
    methods = []
    for name in ('first', 'second'):
        for i in reversed(range(12)):
            root = exp/'pool'/str(i)
            root.mkdir(parents=True, exist_ok=True)
            file = root/f'Test{i}.java'
            file.write_text(f'class Test{i} {{}}')
            methods.append(dict(id=f'{i}-{name}', file=str(file.relative_to(exp)), file_hash=str(i),
                                execution_hash=f'{i}-{name}', **{'class':f'Test{i}'}, method=name))
    return dict(index=1, sha='fixture', methods=methods, survival=True, selection='affected',
                work='work/coverage', output='result.json', scope_files=['src/main/java/P.java'])


def root_worker(exp, compile_root, list_root):
    def execute(command, cwd, log, timeout):
        if 'SourceInventory' in command:
            log.write_text('')
        elif 'SnapshotCompiler' in command:
            compile_root(int(log.parent.name))
        elif 'DependencySources' in command:
            if log.name == 'production-sources.tsv':
                log.write_text('C\tP.java\tP\n')
            else:
                root = Path(command[-1])
                if not list_root(int(root.name), log.name):
                    return dict(exit_code=1)
                file, = root.glob('*.java')
                log.write_text(f'I\t{file.name}\tP\n')
        elif 'PerTestCoverage' in command:
            for row in Path(command[-1]).read_text().splitlines():
                output, _, selection, *_ = row.split('\t')
                output = Path(output)
                output.mkdir(parents=True)
                cls, name = Path(selection).read_text().strip().split('\t')
                (output/'tests.tsv').write_text(f'0\t{cls}\t{name}\tSUCCESSFUL\t\n')
                (output/'0.tsv').write_text('src/main/java/P.java\t1\ttrue\n')
                if cls != 'Test11':  # Neither method has runtime data for this root.
                    (output/'0.classes').write_text('')
        return dict(exit_code=0, log=str(log.relative_to(exp)))

    return SimpleNamespace(EXP=exp, HELPERS=exp, JVM=dict(jacoco='1g', javac='256m'),
                           TIMEOUTS=dict(compile=30, test_class=1), classpath=lambda _: (exp, ''),
                           jacoco_version=lambda _: '0.8.14', execute=execute, write_json=write_json)


def test_root_phase_bounds_order_and_dependency_errors(tmp_path):
    from threading import Barrier, Lock, get_ident
    job = root_job(tmp_path)
    caller = get_ident()
    results = []
    for workers in (1, 4):
        lock = Lock()
        gate = Barrier(workers, timeout=10)
        active = 0
        peak = {}
        listed = {}

        def visit(phase, index):
            nonlocal active
            if workers == 1:
                assert get_ident() == caller
            with lock:
                active += 1
                peak[phase] = max(peak.get(phase, 0), active)
            if index < workers:
                gate.wait()
            with lock:
                active -= 1

        def list_root(index, name):
            assert name == f'test-{index-1}-sources.tsv'
            listed[index] = listed.get(index, 0) + 1
            visit('listing', index-1)
            return index != 3

        worker = root_worker(tmp_path, lambda index: visit('compile', index), list_root)
        policy_coverage.run(worker, {**job, 'chunk_workers':workers})
        result = read_json(tmp_path/job['output'])
        assert peak == {'compile':workers, 'listing':workers}
        assert listed == dict.fromkeys(range(1, 12), 1)
        assert [Path(row['log']).parent.name for row in result['compile']] == list(map(str, range(12)))*2
        # A file compiled alone reads its folder in place: no scratch copy without a retry.
        assert all(row['compiled_source_root'] == row['source_root'] for row in result['compile'])
        assert not list((tmp_path/'work/coverage/snapshots').glob('*/sources'))
        assert [row['sources'] for row in result['compile']] == [[f'Test{i}.java'] for i in reversed(range(12))]*2
        for method in result['methods']:
            record = method['dependency_record']
            if method['class'] == 'Test11':
                assert record['reason'] == 'missing execution'
            elif method['class'] == 'Test8':
                assert record == dict(version=4, selection='affected', files=[], unbounded=True,
                                      reason='Cannot parse dependency sources')
            else:
                assert record['files'] == ['src/main/java/P.java']
        results.append(result)
    assert results[0] == results[1]


def test_compile_failure_uses_root_order_and_cancels_unstarted_roots(tmp_path):
    from threading import Barrier
    job = root_job(tmp_path)
    messages = []
    for workers in (1, 4):
        gate = Barrier(workers, timeout=10)
        started = []
        def fail(index):
            started.append(index)
            gate.wait()
            raise ValueError(f'fixture compile failure for root {index}')
        with pytest.raises(ValueError) as error:
            policy_coverage.run(root_worker(tmp_path, fail, None), {**job, 'chunk_workers':workers})
        messages.append(str(error.value))
        assert sorted(started) == list(range(workers))
    assert messages == ['fixture compile failure for root 0']*2


@pytest.mark.parametrize('workers', [1, 4])
def test_undiagnosed_compile_failure_precedes_later_root_exception(tmp_path, workers):
    job = root_job(tmp_path)
    job['selection'] = 'all'
    (tmp_path/'pool/11/Test11.java').unlink()

    def fail(index):
        raise ValueError(f'later compile failure for root {index}')

    with pytest.raises(RuntimeError, match='Snapshot failed without diagnostics for selected sources'):
        policy_coverage.run(root_worker(tmp_path, fail, None), {**job, 'chunk_workers':workers})


def test_generated_files_compile_alone_and_the_developer_tree_together(tmp_path):
    """Two generated files of one folder are two compilations with classes of
    their own; the developers' tree stays one. Each root's sources are listed once."""
    methods = []
    for folder, extra in (('dev/src-test-t/java', dict(source_root='dev/src-test-t/java', resource_root='dev/src-test-t')),
                          ('generated/pool', {})):
        (tmp_path/folder).mkdir(parents=True)
        for name in ('First', 'Second'):
            cls = folder.split('/')[0].capitalize()+name
            (tmp_path/folder/f'{cls}.java').write_text(f'class {cls} {{}}')
            (tmp_path/folder/'Helper.java').write_text('class Helper {}')
            methods.append(dict(id=cls, file=f'{folder}/{cls}.java', file_hash=cls, execution_hash=cls,
                                **{'class':cls}, method='works', **extra))
    compiled = []; listed = []; classpaths = {}
    def execute(command, cwd, log, timeout):
        if 'SourceInventory' in command:
            sources = sorted(Path(command[command.index('SourceInventory')+1]).glob('*.java'))
            log.write_text(''.join(f'C\t{p.stem}\tclass\ttrue\t{p.stem}\t{p}\n'+('' if p.stem == 'Helper' else f'M\t{p.stem}\tworks\tplain\n')
                                   for p in sources))
        elif 'SnapshotCompiler' in command:
            n = command.index('SnapshotCompiler')
            scratch = Path(command[command.index('-sourcepath')+1])
            compiled.append((sorted(Path(line).name for line in Path(command[n+1]).read_text().splitlines()),
                             sorted(p.name for p in scratch.glob('*.java')), command[command.index('-d')+1]))
        elif 'DependencySources' in command:
            listed.append(Path(command[-1]).name if log.name != 'production-sources.tsv' else 'production')
            log.write_text('')
        elif 'PerTestCoverage' in command:
            for row in Path(command[-1]).read_text().splitlines():
                output, _, selection, runtime, *_ = row.split('\t')
                output = Path(output); output.mkdir(parents=True)
                cls, name = Path(selection).read_text().strip().split('\t')
                classpaths[cls] = runtime.split(':')[0]
                (output/'tests.tsv').write_text(f'0\t{cls}\t{name}\tSUCCESSFUL\t\n')
                (output/'0.tsv').write_text('src/main/java/P.java\t1\ttrue\n')
                (output/'0.classes').write_text('')
        return dict(exit_code=0, log=str(log.relative_to(tmp_path)))
    worker = SimpleNamespace(EXP=tmp_path, HELPERS=tmp_path, JVM=dict(jacoco='1g', javac='256m'),
                             TIMEOUTS=dict(compile=30, test_class=1), classpath=lambda _: (tmp_path, ''),
                             jacoco_version=lambda _: '0.8.14', execute=execute, write_json=write_json)
    policy_coverage.run(worker, dict(index=1, sha='fixture', methods=methods, survival=True, selection='affected',
                                     work='work/coverage', output='result.json', scope_files=['src/main/java/P.java']))
    developers = ['DevFirst.java', 'DevSecond.java', 'Helper.java']
    folder = ['GeneratedFirst.java', 'GeneratedSecond.java', 'Helper.java']
    # A generated file compiles with the folder's helper and without the other test file.
    assert sorted(compiled) == sorted([(developers, developers, classpaths['DevFirst']),
                                       (['GeneratedFirst.java', 'Helper.java'], folder, classpaths['GeneratedFirst']),
                                       (['GeneratedSecond.java', 'Helper.java'], folder, classpaths['GeneratedSecond'])])
    assert classpaths['DevFirst'] == classpaths['DevSecond']
    assert len({classpaths[name] for name in ('DevFirst', 'GeneratedFirst', 'GeneratedSecond')}) == 3
    assert sorted(listed) == ['0', '1', 'production']
    assert {t['class']: t['state'] for t in read_json(tmp_path/'result.json')['methods']} == dict.fromkeys(
        ('DevFirst', 'DevSecond', 'GeneratedFirst', 'GeneratedSecond'), 'pass')


def test_inventory_keeps_every_file_that_declares_a_test_class(tmp_path):
    """Two generated files of one folder may declare the same class name."""
    from test_survival.adapters.snapshot_compile import test_source_files
    files = [tmp_path/name for name in ('One.java', 'Two.java', 'Helper.java')]
    def execute(command, cwd, log, timeout):
        log.write_text(''.join(f'C\t{cls}\tclass\ttrue\t{cls}\t{path}\n' for cls, path in zip(('p.Twin', 'p.Twin', 'p.Helper'), files))
                       +'M\tp.Twin\tworks\tplain\n')
        return dict(exit_code=0)
    w = SimpleNamespace(HELPERS=tmp_path, JVM=dict(javac='256m'), TIMEOUTS=dict(compile=30), execute=execute)
    assert test_source_files(w, tmp_path, tmp_path, tmp_path/'part') == {f.resolve() for f in files[:2]}


def test_inventory_and_compile_helpers_start_as_short_lived_jvms(tmp_path, monkeypatch):
    """A batch starts one compile helper per generated file: none sizes itself for every core."""
    from test_survival.adapters.snapshot_compile import EXTERNAL_JVM_OPTIONS, compile_snapshot
    for name in EXTERNAL_JVM_OPTIONS:
        monkeypatch.delenv(name, raising=False)
    (tmp_path/'folder').mkdir(); (tmp_path/'folder/Test.java').write_text('class Test {}')
    commands = []
    def execute(command, cwd, log, timeout):
        commands.append(command)
        if 'SourceInventory' in command:
            log.write_text('')
        return dict(exit_code=0, log=str(log))
    w = SimpleNamespace(HELPERS=tmp_path, JVM=dict(javac='256m'), TIMEOUTS=dict(compile=30), execute=execute)
    compile_snapshot(w, tmp_path/'folder', [tmp_path/'folder/Test.java'], tmp_path/'part', 'cp', tmp_path,
                     alone=True, helper_classes=tmp_path)
    assert [next(a for a in c if a in ('SourceInventory', 'SnapshotCompiler')) for c in commands] == ['SourceInventory', 'SnapshotCompiler']
    options = ['-XX:TieredStopAtLevel=1', '-XX:CICompilerCount=1', '-XX:+UseSerialGC']
    for command in commands:
        helper = next(i for i, a in enumerate(command) if a in ('SourceInventory', 'SnapshotCompiler'))
        # JVM options only: nothing after the helper's name, where javac reads its own options, changed.
        assert command[:helper] == ['java', '-Xmx256m', *options, '-cp', str(tmp_path)]
        assert not set(options) & set(command[helper:])


@pytest.mark.parametrize('environment,expected', [
    ({}, ['-XX:TieredStopAtLevel=1', '-XX:CICompilerCount=1', '-XX:+UseSerialGC']),
    ({'JAVA_TOOL_OPTIONS': '', '_JAVA_OPTIONS': '-Dfile.encoding=UTF-8 -XX:+UseCompressedOops -XX:+UseGCOverheadLimit'},
     ['-XX:TieredStopAtLevel=1', '-XX:CICompilerCount=1', '-XX:+UseSerialGC']),
    # A second collector stops the JVM before main ("Multiple garbage collectors selected").
    ({'JAVA_TOOL_OPTIONS': '-XX:+UseG1GC'}, ['-XX:TieredStopAtLevel=1', '-XX:CICompilerCount=1']),
    ({'_JAVA_OPTIONS': '-Xss2m -XX:+UseParallelGC'}, ['-XX:TieredStopAtLevel=1', '-XX:CICompilerCount=1']),
    ({'JDK_JAVA_OPTIONS': '-XX:-UseSerialGC -XX:+UseZGC'}, ['-XX:TieredStopAtLevel=1', '-XX:CICompilerCount=1']),
    # One compiler thread does not fit the tiers a runner asks for itself.
    ({'_JAVA_OPTIONS': '-XX:TieredStopAtLevel=4'}, ['-XX:+UseSerialGC']),
    ({'JAVA_TOOL_OPTIONS': '-XX:-TieredCompilation'}, ['-XX:+UseSerialGC']),
    ({'JDK_JAVA_OPTIONS': '-XX:CICompilerCount=3'}, ['-XX:+UseSerialGC']),
    ({'JAVA_TOOL_OPTIONS': '-Xint', '_JAVA_OPTIONS': '-XX:+UseShenandoahGC'}, []),
    # Options kept in a file are not visible here: the runner's options stand alone.
    ({'JDK_JAVA_OPTIONS': '@/runner/java.args'}, []),
    ({'JDK_JAVA_OPTIONS': '-Dfile.encoding=UTF-8 @/runner/java.args'}, []),
    ({'JDK_JAVA_OPTIONS': '"@/runner dir/java.args"'}, []),
    ({'JDK_JAVA_OPTIONS': "--add-opens java.base/java.lang=ALL-UNNAMED '@/runner dir/java.args'"}, []),
    ({'JDK_JAVA_OPTIONS': '-Dcontact=team@example.org'}, []),
    ({'JDK_JAVA_OPTIONS': '--add-opens java.base/java.lang=ALL-UNNAMED'}, ['-XX:TieredStopAtLevel=1', '-XX:CICompilerCount=1', '-XX:+UseSerialGC']),
    ({'JAVA_TOOL_OPTIONS': '-XX:+Use"G1"GC'}, ['-XX:TieredStopAtLevel=1', '-XX:CICompilerCount=1']),
    ({'_JAVA_OPTIONS': '"-XX:VMOptionsFile=/runner dir/vm.options"'}, []),
    ({'JAVA_TOOL_OPTIONS': '-XX:VMOptionsFile=/runner/vm.options'}, []),
    ({'_JAVA_OPTIONS': '-XX:Flags=/runner/.hotspotrc'}, []),
    ({'JAVA_TOOL_OPTIONS': '-Dcontact=team@example.org'}, ['-XX:TieredStopAtLevel=1', '-XX:CICompilerCount=1', '-XX:+UseSerialGC']),
])
def test_helper_jvm_options_leave_the_runners_own_choices(environment, expected):
    from test_survival.adapters.snapshot_compile import helper_jvm
    assert helper_jvm(environment) == expected


@pytest.mark.parametrize('job,inherited,first', [
    (dict(survival=True, test_jvm_tiers='first'), None, True),
    # The host's choice, stated in the job, is the only one. A value the worker
    # inherits from its image or an env file is neither keyed nor recorded by the
    # host, so it starts nothing; nor does it cancel the profile the host chose.
    (dict(survival=True, test_jvm_tiers='first'), 'default', True),
    (dict(survival=True), 'first', False),
    (dict(survival=True), None, False),
    (dict(test_jvm_tiers='first'), 'first', False),
    (dict(), 'first', False),
])
def test_first_tier_profile_starts_only_survival_batch_jvms_on_the_first_tier(tmp_path, monkeypatch, job, inherited, first):
    from test_survival.adapters.snapshot_compile import EXTERNAL_JVM_OPTIONS
    for name in (*EXTERNAL_JVM_OPTIONS, 'SURVIVAL_JVM_JACOCO', 'SURVIVAL_JVM_TEST_TIERS'):
        monkeypatch.delenv(name, raising=False)
    if inherited:
        monkeypatch.setenv('SURVIVAL_JVM_TEST_TIERS', inherited)
    monkeypatch.setattr(policy_coverage, 'filtered_roots', lambda exp, methods, *args: methods)
    monkeypatch.setattr(policy_coverage, 'compile_snapshot', lambda *a, **kw: (tmp_path/'classes', {'exit_code':0}))
    monkeypatch.setattr(policy_coverage, 'test_source_files', lambda *a, **kw: set())
    tests = [dict(id=str(i), file=f'pool/{i}/Test.java', source_root=f'pool/{i}', file_hash=str(i),
                  execution_hash=str(i), **{'class':'Test'}, method='works') for i in range(3)]
    calls = []
    def execute(command, cwd, log, timeout):
        if 'PerTestCoverage' not in command:
            return dict(exit_code=0)
        calls.append(command)
        for row in Path(command[-1]).read_text().splitlines():
            output = Path(row.split('\t')[0]); output.mkdir(parents=True)
            (output/'tests.tsv').write_text('0\tTest\tworks\tSUCCESSFUL\t\n')
            (output/'0.tsv').write_text('src/main/java/p/Production.java\t1\ttrue\n')
        return dict(exit_code=0, timeout=False, log=str(log.relative_to(tmp_path)))
    w = SimpleNamespace(EXP=tmp_path, HELPERS=tmp_path, JVM={'jacoco':'1g'},
                        TIMEOUTS={'compile':30, 'test_class':10}, classpath=lambda _: (tmp_path, ''),
                        jacoco_version=lambda _: '0.8.14', execute=execute, write_json=write_json)
    policy_coverage.run(w, dict(index=1, sha='sha', methods=tests, work='work/job', output='result.json',
                                scope_files=['src/main/java/p/Production.java'], scope_classes=['p.Production'],
                                **job))
    jvm = read_json(tmp_path/'result.json')['jvm']
    if first:
        # JVM options stand before the agent and the class path: nothing the helper reads changed.
        assert [command[:3] for command in calls] == [['java', '-Xmx1g', '-XX:TieredStopAtLevel=1']]
        assert jvm == dict(configured='1g', effective='1g', environment={}, tiers='first', options=['-XX:TieredStopAtLevel=1'])
    else:
        assert calls and not any(a.startswith('-XX:') for command in calls for a in command)
        assert jvm == dict(configured='1g', effective='1g', environment={})


@pytest.mark.parametrize('environment,expected', [
    ({}, ['-XX:TieredStopAtLevel=1']),
    # The collector and the thread counts of a test JVM are never the tool's choice.
    ({'JAVA_TOOL_OPTIONS': '-XX:+UseG1GC -XX:ParallelGCThreads=4', '_JAVA_OPTIONS': '-Dfile.encoding=UTF-8'}, ['-XX:TieredStopAtLevel=1']),
    ({'JDK_JAVA_OPTIONS': '--add-opens java.base/java.lang=ALL-UNNAMED'}, ['-XX:TieredStopAtLevel=1']),
    # A runner that configures the JIT keeps its tiers.
    ({'_JAVA_OPTIONS': '-XX:TieredStopAtLevel=4'}, []),
    ({'JAVA_TOOL_OPTIONS': '-XX:-TieredCompilation'}, []),
    ({'JAVA_TOOL_OPTIONS': '-XX:-"Tiered"Compilation'}, []),
    ({'JDK_JAVA_OPTIONS': '-XX:CICompilerCount=3'}, []),
    ({'JAVA_TOOL_OPTIONS': '-Xint'}, []),
    ({'_JAVA_OPTIONS': '-Xcomp'}, []),
    # Options kept in a file are not visible here.
    ({'JDK_JAVA_OPTIONS': '"@/runner dir/java.args"'}, []),
    ({'JAVA_TOOL_OPTIONS': '-XX:VMOptionsFile=/runner/vm.options'}, []),
    ({'_JAVA_OPTIONS': '-XX:Flags=/runner/.hotspotrc'}, []),
])
def test_test_jvm_option_leaves_the_runners_own_jit_settings(environment, expected):
    from test_survival.adapters.snapshot_compile import test_jvm
    assert test_jvm(environment) == expected


@pytest.mark.parametrize('broken,expected', [(None, [['Helper.java', 'Other.java', 'Test.java']]),
                                             ('Test.java', [['Helper.java', 'Other.java', 'Test.java']]),
                                             ('Helper.java', [['Helper.java', 'Other.java', 'Test.java'], ['Other.java', 'Test.java']])])
def test_file_compiled_alone_copies_its_folder_only_to_retry(tmp_path, broken, expected):
    import base64
    from test_survival.adapters.snapshot_compile import compile_snapshot
    root = tmp_path/'folder'; root.mkdir()
    for name in ('Test.java', 'Neighbour.java', 'Helper.java', 'Other.java'):
        (root/name).write_text('class X {}')
    attempts = []
    def execute(command, cwd, log, timeout):
        n = command.index('SnapshotCompiler')
        listed = [Path(line) for line in Path(command[n+1]).read_text().splitlines()]
        sourcepath = Path(command[command.index('-sourcepath')+1])
        attempts.append((sorted(p.name for p in listed), sourcepath, sorted(p.name for p in sourcepath.glob('*.java'))))
        failed = [p for p in listed if p.name == broken]
        Path(command[n+2]).write_text('\n'.join('\t'.join(base64.b64encode(v.encode()).decode() for v in (str(p), 'fixture error')) for p in failed))
        return dict(exit_code=int(bool(failed)), log=str(log))
    w = SimpleNamespace(HELPERS=tmp_path, JVM=dict(javac='256m'), TIMEOUTS=dict(compile=30), execute=execute)
    part = tmp_path/'part'
    classes, result = compile_snapshot(w, root, [root/'Test.java'], part, '', tmp_path, alone=True,
                                       tests={(root/'Test.java').resolve(), (root/'Neighbour.java').resolve()}, helper_classes=tmp_path)
    assert [names for names, _, _ in attempts] == expected
    assert attempts[0][1] == root.resolve()  # the first attempt reads the folder itself
    assert sorted(p.name for p in root.glob('*.java')) == ['Helper.java', 'Neighbour.java', 'Other.java', 'Test.java']
    assert (part/'sources').exists() == (broken == 'Helper.java')
    if broken == 'Helper.java':
        # The retry cannot rediscover the removed helper, and the folder keeps it.
        assert attempts[1][1] == part/'sources' and attempts[1][2] == ['Neighbour.java', 'Other.java', 'Test.java']
    assert result['exit_code'] == (1 if broken == 'Test.java' else 0)
    assert set(result['removed']) == ({broken} if broken else set())
    assert result['source_count'] == {None: 3, 'Test.java': 0, 'Helper.java': 2}[broken]
    assert classes.is_dir() and not result['snapshot_full_suite']
