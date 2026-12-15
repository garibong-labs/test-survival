"""Container-side coverage with bounded, sequential snapshot batches."""
import base64
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from threading import Lock
import shutil
from zipfile import ZipFile

from .snapshot_compile import compile_snapshot, filtered_roots, test_jvm, test_source_files
from .dependencies import RECORD_VERSION
from . import test_data_runtime
import sys


COVERAGE_VERSION = 3  # Retry legacy missing records with bounded instrumentation.
MAX_SNAPSHOT_GROUPS = 8
# Candidate suites run every test in its own isolated class loader. Tests that leave
# threads behind keep their loader and its classes alive, so metaspace grows with the
# number of tests executed by one JVM. Bound that number per JVM; the explicit exit
# at the end of each JVM discards the leaked threads and loaders together.
CANDIDATE_TESTS_PER_GROUP = 64
CANDIDATE_GROUPS_PER_JVM = 1
# Coverage lost by a failed batch JVM is unavailable, and a group lacking one
# member's lines has no coverage at that index. Before a survival batch gives up
# the lines of a failed JVM's groups, it runs each group again in a JVM of its own
# with this many times the heap: one test file can exhaust the heap or the stack
# only together with the files that ran before it in the same JVM.
ALONE_HEAP_FACTOR = 2


def scaled_heap(heap, factor=ALONE_HEAP_FACTOR):
    """An -Xmx size times factor, in the same unit; an unparsable size unchanged."""
    number = heap.rstrip('kKmMgGtT')
    return str(int(number)*factor)+heap[len(number):] if number.isdigit() else heap


def includes_pattern(classes):
    """JaCoCo package patterns for the production scope (including nested types)."""
    patterns = set()
    for cls in classes:
        package, _, name = cls.rpartition('.')
        if package:
            patterns.add(package+'.*')
        else:
            # A bare '*' would also instrument every dependency package.
            patterns.update((name, name+'$*'))
    return ':'.join(sorted(patterns))


def developer_tree(test):
    """The developers' suite is one source tree and is compiled as one: its
    root is the java folder of the test tree it reads its data from. A generated
    file is a candidate of its own and shares a folder only by the generator's
    layout."""
    root = test.get('source_root')
    return root is not None and Path(root) == Path(test.get('resource_root', 'dev/src-test-t'))/'java'


def compile_roots(w, selected, work, cp, folder, tool_helper, selected_only, run_tasks):
    # A unit is a root, or one file of a root that is compiled alone.
    # A later unit can fail while an earlier unit is still compiling. Skip
    # unstarted work after the failure, but let earlier units report their
    # own errors. run_tasks consumes results (and errors) in unit order.
    first_failure = len(selected)
    lock = Lock()
    # The files of one folder share its source listing and its inventory of test files.
    shared = list(dict.fromkeys(root for root, alone in selected if alone is not None))
    def inventory(item):
        number, root = item
        return (test_source_files(w, root, folder, work/'inventories'/str(number), tool_helper),
                sorted(root.resolve().rglob('*.java')))
    inventories = dict(zip(shared, run_tasks(inventory, enumerate(shared))))

    def compile_one(item):
        nonlocal first_failure
        number, unit = item
        root, alone = unit
        with lock:
            if number > first_failure:
                return
        try:
            tests, sources = inventories.get(root, (None, None))
            classes, compiled = compile_snapshot(w, root, selected[unit], work/'snapshots'/str(number), cp, folder,
                                                 full_suite=True, selected_only=selected_only, alone=alone is not None,
                                                 tests=tests, sources=sources, helper_classes=tool_helper)
            if compiled['exit_code'] and any(str(file.relative_to(root)) not in compiled.get('removed', {})
                                             for file in selected[unit]):
                raise RuntimeError('Snapshot failed without diagnostics for selected sources')
            return classes, compiled
        except Exception:
            with lock:
                first_failure = min(first_failure, number)
            raise

    return dict(zip(selected, run_tasks(compile_one, enumerate(selected))))


def run(w, job):
    work = w.EXP/job['work']
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    original = job['methods']
    dependencies = None
    dependency_error = ''
    if job.get('survival'):
        job = {**job, 'methods': filtered_roots(w.EXP, original, work/'sources', job.get('excluded_files', []))}
    folder, cp = w.classpath(job['index'])
    version = w.jacoco_version(folder/'target/classes')
    agent = w.EXP/f'work/libs/org.jacoco.agent-{version}-runtime.jar'
    cli = w.EXP/f'work/libs/org.jacoco.cli-{version}-nodeps.jar'
    helper = work/'helper'; helper.mkdir()
    tool_helper = work/'tool-helper'; tool_helper.mkdir()
    helper_cp = cp+':'+str(cli)+':'+str(agent)
    helper_sources = ['PerTestCoverage.java','PerTestCoverageLoader.java','SourceInventory.java','DependencySources.java','SnapshotCompiler.java']
    production = job.get('coverage_universe') == 'production'
    if production:
        helper_sources.append('ProductionUniverse.java')
    compiled = w.execute(['javac', '-cp', helper_cp, '-d', str(tool_helper), *[str(w.HELPERS/name) for name in helper_sources]], folder, work/'helper.txt', w.TIMEOUTS['compile'])
    if compiled['exit_code']:
        raise RuntimeError('Cannot compile per-test coverage launcher')
    # Compile tools once per batch, without exposing analysis/compiler helpers
    # on the frozen tests' runtime classpath.
    for path in tool_helper.glob('PerTestCoverage*.class'): shutil.copy2(path, helper/path.name)
    if job.get('survival') and job.get('selection') == 'affected':
        from .dependencies import Dependencies
        try:
            dependencies = Dependencies(w, folder, work, tool_helper)
        except (OSError, ValueError, RuntimeError) as exc:
            dependency_error = str(exc)
    dependency_inputs = {}
    workers = job.get('chunk_workers', 1)
    def run_tasks(function, items):
        if workers == 1:
            return map(function, items)
        with ThreadPoolExecutor(max_workers=workers) as executor:
            return list(executor.map(function, items))

    groups = defaultdict(list)
    selected = defaultdict(list)
    # Screening compiled every generated file by itself. Compiling the test
    # files of a folder together lets one file's declarations (a stand-in for
    # a production class) fail or redirect the tests of the others. Suite modes
    # and the developers' tree keep one compilation per root.
    together = bool(job.get('candidate_suite') or job.get('full_suite'))
    for ordinal, (t, source) in enumerate(zip(job['methods'], original)):
        root = t.get('source_root', str(Path(t['file']).parent))
        unit = (w.EXP/root, None if together or developer_tree(source) else t['file'])
        selected[unit].append(w.EXP/t['file'])
        group = ordinal // CANDIDATE_TESTS_PER_GROUP if job.get('candidate_suite') else 'suite' if job.get('full_suite') else t.get('execution_hash', t['file_hash'])
        groups[unit, group, t.get('resource_root', 'dev/src-test-t')].append(t)
    snapshots = compile_roots(w, selected, work, cp, folder, tool_helper, job.get('selection') == 'affected', run_tasks)
    alone = {file for _, file in selected if file is not None}
    manifest = []; outputs = []; compile_runs = []; rejected = []
    for number, ((unit, _, _), tests) in enumerate(groups.items()):
        part = work/str(number); part.mkdir()
        root = unit[0]
        classes, compiled = snapshots[unit]
        compile_runs.append(compiled)
        retained = []
        for t in tests:
            relative = str((w.EXP/t['file']).relative_to(root))
            diagnostics = compiled.get('removed', {}).get(relative)
            if diagnostics is not None:
                rejected.append(dict(t, state='compile-fail', message='\n'.join(diagnostics)[:4000], lines=[]))
            else:
                retained.append(t)
        tests = retained
        if not tests:
            continue
        for t in tests:
            dependency_inputs[(t['class'], t['method'], t.get('execution_hash',t['file_hash']))] = (classes, root, w.EXP/t['file'])
        selection = part/'selectors.tsv'
        selection.write_text('\n'.join(sorted({t['class'] if job.get('full_suite') else t['class']+'\t'+t['method'] for t in tests}))+'\n')
        resource_root = w.EXP/tests[0].get('resource_root', 'dev/src-test-t')
        runtime = ':'.join(map(str, [classes, helper, helper_cp, 'src/test/resources', 'src/test/suite']))
        output = part/'dumps'
        outputs.append((output, tests))
        fields = [output, folder/'target/classes', selection, runtime]
        fields.append(resource_root)
        manifest.append('\t'.join(map(str, fields)))
    manifest_path = work/'batches.tsv'; manifest_path.write_text('\n'.join(manifest)+'\n' if manifest else '')
    scope_options = ['-Dsurvival.coverage.isolateMethods=true'] if job.get('candidate_suite') else []
    initializer_agent = None
    agent_options = 'output=none,dumponexit=false'
    override = os.environ.get('SURVIVAL_JVM_JACOCO')
    heap = override or w.JVM['jacoco']
    if production or job.get('survival'):
        scope_file = work/'scope-files.txt'
        scope_file.write_text('\n'.join(job['scope_files'])+'\n')
        if production:
            binaries = work/'production-classes.tsv'
            universe_file = work/'universe.tsv'
            inventory = w.execute(['java', '-Xmx'+heap, '-cp', str(tool_helper)+':'+helper_cp,
                                   'ProductionUniverse', str(scope_file), str(folder/'target/classes'),
                                   str(binaries), str(universe_file)], folder, work/'universe.txt', w.TIMEOUTS['compile'])
            if inventory['exit_code'] or inventory.get('timeout'):
                raise RuntimeError('Cannot enumerate executable production lines')
            scope_options.append('-Dsurvival.coverage.production='+str(binaries))
        else:
            scope_options.append('-Dsurvival.coverage.scope='+str(scope_file))
        if job.get('survival') and job.get('selection') == 'affected':
            scope_options += ['-Dsurvival.dependencies=true']
            from .dependencies import class_inventory
            # Instrument exact production binaries, not third-party packages.
            classes = class_inventory(folder/'target/classes')
            agent_options += ',includes='+(':'.join(n.replace('/', '.') for n in sorted(classes)) or '__no_production__')
            initializer_agent = work/'initializers.jar'
            with ZipFile(initializer_agent, 'w') as jar:
                jar.writestr('META-INF/MANIFEST.MF', 'Manifest-Version: 1.0\nPremain-Class: PerTestCoverage$Initializers\n\n')
                for path in helper.glob('PerTestCoverage*.class'): jar.write(path, path.name)
        elif production:
            names = (row.split('\t', 1)[0].replace('/', '.') for row in binaries.read_text().splitlines())
            agent_options += ',includes='+(includes_pattern(names) or '__no_production__')
        else:
            agent_options += ',includes='+includes_pattern(job['scope_classes'])
    # The host states the JIT profile of a survival batch in its job and keys the
    # batch's records by it. SURVIVAL_JVM_TEST_TIERS in this worker's own
    # environment (an image, an env file) is not the host's choice and is not read.
    tiers = job.get('test_jvm_tiers', 'default') if job.get('survival') else 'default'
    tier_options = test_jvm() if tiers == 'first' else []
    jvm = dict(configured=w.JVM['jacoco'], effective=heap,
               environment={'SURVIVAL_JVM_JACOCO': override} if override else {})
    if tiers != 'default':
        jvm['tiers'] = tiers
        jvm['options'] = tier_options
    w.write_json(work/'coverage-jvm.json', dict(jvm=jvm, agent_options=agent_options))
    methods = rejected; universe = set(); runs = []; files = []; successful = []
    step = CANDIDATE_GROUPS_PER_JVM if job.get('candidate_suite') else MAX_SNAPSHOT_GROUPS
    alone_heap = scaled_heap(heap)
    def launch(start, stop=None, chunk=None, launch_heap=heap):
        stop = start+step if stop is None else stop
        chunk = chunk or work/'chunks'/str(start//step); chunk.mkdir(parents=True)
        chunk_manifest = chunk/'batches.tsv'
        chunk_manifest.write_text('\n'.join(manifest[start:stop])+'\n')
        chunk_outputs = outputs[start:stop]
        tests = [t for _, members in chunk_outputs for t in members]
        memory = chunk/'memory.tsv'
        initializer_options = []
        if initializer_agent is not None:
            # Each JVM inventories only its own snapshots, not every compiled
            # root in the index. Otherwise startup grows with unrelated chunks.
            roots = {folder/'target/classes'} | {
                dependency_inputs[t['class'],t['method'],t.get('execution_hash',t['file_hash'])][0] for t in tests}
            initializer_options = ['-Dsurvival.initializer.roots='+os.pathsep.join(map(str, sorted(roots))),
                                   '-javaagent:'+str(initializer_agent)]
        with test_data_runtime.runtime_slot(w.EXP/'work/runtime/slots') as cwd:
            staging = ['-Dsurvival.python='+sys.executable, '-Dsurvival.stage='+test_data_runtime.__file__]
            run = w.execute(['java', '-Xmx'+launch_heap, *tier_options, *staging, *scope_options, '-Dsurvival.memory='+str(memory),
                             f'-javaagent:{agent}={agent_options}', *initializer_options, '-cp', str(helper)+':'+helper_cp,
                             'PerTestCoverage', str(chunk_manifest)], cwd, chunk/'console.txt',
                            w.TIMEOUTS['test_class']*len(tests))
        measured_memory = {key:int(value) for line in memory.read_text().splitlines() for key,value in [line.split('\t')]} if memory.exists() else {}
        heap_evidence = {} if launch_heap == heap else dict(heap=launch_heap)
        return chunk, chunk_outputs, tests, dict(run, manifest=str(chunk_manifest.relative_to(w.EXP)), groups=len(chunk_outputs),
                                                 memory=measured_memory, **heap_evidence)
    failed_run = lambda run: bool(run['exit_code'] or run.get('timeout'))
    def measure(start):
        """A chunk's launch, then each group of a failed survival chunk alone."""
        attempts = [launch(start)]
        chunk, chunk_outputs, _, run = attempts[0]
        if failed_run(run) and job.get('survival'):
            for offset, (output, _) in enumerate(chunk_outputs):
                # A failed JVM can leave partial dumps; the retry writes its own.
                shutil.rmtree(output, ignore_errors=True)
                attempts.append(launch(start+offset, start+offset+1, chunk/'alone'/str(offset), alone_heap))
                attempts[-1][3]['retry'] = 'alone'
        return attempts
    lost = False
    for attempts in run_tasks(measure, range(0, len(manifest), step)):
        chunk, chunk_outputs, tests, run = attempts[0]
        runs.extend(attempt[3] for attempt in attempts)
        if not failed_run(run):
            successful.extend(chunk_outputs)
            continue
        if not job.get('survival'):
            raise RuntimeError('Per-test coverage JVM failed; see '+str(chunk/'console.txt'))
        unmeasured = []
        for _, group_outputs, group_tests, retry in attempts[1:]:
            if failed_run(retry):
                unmeasured.extend(group_tests)
            else:
                successful.extend(group_outputs)
        if unmeasured:
            lost = True
            failed = fallback(w, {**job, 'methods':unmeasured}, original, chunk, alone)
            methods.extend(failed['methods']); files.extend(failed['files'])
    scope = set(job.get('scope_files', []))
    records = []
    for output, tests in successful:
        observed = defaultdict(list); covered = defaultdict(set); runtime = defaultdict(set); runtime_missing = set(); unbounded = set()
        path = output/'tests.tsv'
        for line in path.read_text().splitlines() if path.exists() else []:
            serial, cls, name, state, message = line.split('\t')
            ident = (cls, name)
            observed[ident].append((state, base64.b64decode(message).decode()))
            dep_path = output/(serial+'.classes')
            if dep_path.exists(): runtime[ident].update(dep_path.read_text().splitlines())
            else: runtime_missing.add(ident)
            if (output/(serial+'.unbounded')).exists(): unbounded.add(ident)
            for item in (output/(serial+'.tsv')).read_text().splitlines():
                file, lineno, hit = item.split('\t'); coordinate = (file, int(lineno))
                if (production or job.get('survival')) and file not in scope:
                    continue
                universe.add(coordinate)
                if hit == 'true': covered[ident].add(coordinate)
        for t in tests:
            ident = (t['class'], t['method']); states = observed[ident]
            state = 'pass' if states and all(s == 'SUCCESSFUL' for s, _ in states) else 'fail' if states else 'absent'
            methods.append(dict(id=t['id'], file_hash=t['file_hash'], execution_hash=t.get('execution_hash', t['file_hash']), **{'class':t['class']}, method=t['method'], state=state,
                                message='\n'.join(m for s, m in states if s != 'SUCCESSFUL' and m)[:4000], lines=sorted(covered[ident])))
            if job.get('survival') and job.get('selection') == 'affected':
                record = dict(version=RECORD_VERSION, selection='affected', files=[], unbounded=True, reason=dependency_error or 'missing execution')
                methods[-1]['dependency_record'] = record
                if dependencies is not None and states and ident not in runtime_missing:
                    inputs = dependency_inputs[(t['class'], t['method'], t.get('execution_hash', t['file_hash']))]
                    records.append((methods[-1], inputs, runtime[ident], ident in unbounded))
    if records:
        dependencies.prepare((inputs[:2] for _, inputs, _, _ in records), run_tasks)
        for method, (classes, root, source), runtime_classes, incomplete in records:
            try:
                record = dependencies.record({**method, 'file':str(source)}, classes, root, runtime_classes)
                if production:
                    record['files'] = sorted(set(record['files']) | {f for f, _ in method['lines']})
                if incomplete:
                    record.update(unbounded=True, reason='incomplete class-initializer attribution')
                method['dependency_record'] = record
            except (ValueError, OSError, RuntimeError) as exc:
                method['dependency_record']['reason'] = str(exc)
    if production:
        universe = {(f, int(n)) for line in universe_file.read_text().splitlines() for f,n in [line.split('\t')]}
    elif job.get('scope_universe'):
        output = work/'universe.tsv'
        analysis = w.execute(['java', '-Xmx'+heap, '-cp', str(helper)+':'+helper_cp,
                              'PerTestCoverage', '--universe', str(folder/'target/classes'),
                              str(output), str(scope_file)], folder, work/'universe.txt', w.TIMEOUTS['compile'])
        if analysis['exit_code'] or analysis.get('timeout'):
            raise RuntimeError('Cannot enumerate executable scope lines')
        universe = {(f, int(n)) for line in output.read_text().splitlines() for f,n in [line.split('\t')]}
    if job.get('survival') and job.get('selection') == 'affected':
        for t in methods:
            t.setdefault('dependency_record', dict(version=RECORD_VERSION, selection='affected', files=[], unbounded=True, reason='no instrumented execution'))
    # A failed chunk whose groups all measured alone lost nothing.
    missing = lost
    w.write_json(w.EXP/job['output'], dict(**({'coverage_universe':'production'} if production else {}),
                                         coverage_status='missing' if missing else 'complete',
                                         coverage_reason='batch JVM failed or timed out' if missing else '',
                                         coverage_version=COVERAGE_VERSION, status='evaluated', index=job['index'], sha=job['sha'], methods=methods,
                                         universe=sorted(universe), runs=runs, jvm=jvm, files=files, compile=compile_runs))


def fallback(w, job, original, work, alone=()):
    """A failed chunk loses coverage, never the index's survival evidence."""
    files = []
    by_file = defaultdict(list)
    for t in job['methods']:
        by_file[t['file']].append(t)
    for n, (filename, tests) in enumerate(by_file.items()):
        files.append(w.run_file(job['index'], 'policy-fallback', filename, tests, work/'fallback'/str(n),
                                retry=False, environment_retry=False, alone=filename in alone))
    methods = []
    originals = {(t.get('execution_hash', t['file_hash']), t['class'], t['method']):t for t in original}
    for file in files:
        for t in file['methods']:
            source = originals[(t.get('execution_hash', t['file_hash']), t['class'], t['method'])]
            state = t['state'] if t['state'] in ('pass', 'absent', 'compile-fail') else 'fail'
            methods.append(dict(source, state=state, message=t.get('message', '')[:4000], flaky=False))
            # Pool source metadata may contain anchor coverage, which is not
            # evidence for this failed launch at the current index.
            methods[-1].pop('lines', None)
    return dict(methods=methods, files=files)
