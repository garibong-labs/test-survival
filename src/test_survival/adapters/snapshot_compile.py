"""Compile frozen snapshots, removing only sources with javac error diagnostics."""
import base64
from collections import defaultdict
import os
from pathlib import Path
import re
import shutil


STRATEGY = 'remove-error-files-v1'
# Variables through which a runner image, Compose file or env file hands every JVM its options.
EXTERNAL_JVM_OPTIONS = ('JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS', 'JDK_JAVA_OPTIONS')


def runner_jvm_options(environment=None):
    """The runner's own JVM options as one string; None where a file holds them.

    Options the runner keeps in a file (a launcher argument file, a VM options
    file) are not read here. The launcher's own quoting and escaping of an
    argument file's name are not followed either: any `@` in its variable
    counts as one.
    """
    environment = os.environ if environment is None else environment
    # The launcher and the VM both drop quotes, wherever they stand in an option.
    external = re.sub(r'["\']', '', ' '.join(environment.get(name) or '' for name in EXTERNAL_JVM_OPTIONS))
    if '@' in (environment.get('JDK_JAVA_OPTIONS') or '') or re.search(r'-XX:(VMOptionsFile|Flags)=', external):
        return None
    return external


def configures_jit(external):
    return bool(re.search(r'-XX:[+-]?(TieredCompilation|TieredStopAtLevel|CICompilerCount)\b|-Xint\b|-Xcomp\b', external))


def helper_jvm(environment=None):
    """Start-up options for the inventory and compile helpers.

    They are short-lived JVMs, and a batch measurement starts one compile
    helper per generated file. The first JIT tier with one compiler thread and
    the serial collector write the same class files with less CPU and fewer
    background threads than the defaults, which size themselves for every core
    of the host. A runner that selects a collector or configures the JIT itself
    keeps its choice: a second collector stops a JVM before main, and a
    compiler count has to fit the tiers the runner asked for. Where a file
    holds the runner's options, the helpers start with those options alone.
    """
    external = runner_jvm_options(environment)
    if external is None:
        return []
    options = []
    if not configures_jit(external):
        options += ['-XX:TieredStopAtLevel=1', '-XX:CICompilerCount=1']
    if not re.search(r'-XX:[+-]Use\w*GC\b', external):
        options.append('-XX:+UseSerialGC')
    return options


def test_jvm(environment=None):
    """Start-up option for the JVMs that run a batch's tests.

    A batch starts one such JVM for every few snapshot groups, and each lives
    for seconds to a couple of minutes. With the default tiers most of its CPU
    goes to the optimizing compiler, whose output a JVM this short-lived barely
    runs. The first tier executes the same bytecode and the coverage agent
    records the same probes, so verdicts and covered lines are unchanged. The
    collector and every thread count stay the JVM's own. A runner that
    configures the JIT itself, or keeps its options in a file, is left alone.
    """
    external = runner_jvm_options(environment)
    return [] if external is None or configures_jit(external) else ['-XX:TieredStopAtLevel=1']


def test_source_files(w, root, folder, part, helper_classes=None):
    """Inventory test declarations without resolving their production references."""
    part.mkdir(parents=True, exist_ok=True)
    inventory = part/'inventory.tsv'
    entry = ['-cp', str(helper_classes), 'SourceInventory'] if helper_classes else [str(w.HELPERS/'SourceInventory.java')]
    parsed = w.execute(['java', '-Xmx'+w.JVM['javac'], *helper_jvm(), *entry, str(root), 'auto'],
                       folder, inventory, w.TIMEOUTS['compile'])
    # Syntax errors still produce partial inventory. Include every discovered test
    # and let the diagnostic compiler classify broken sources, rather than aborting.
    # Two generated files of one folder can declare the same class name. Each
    # of them is a test file: neither may pass for a helper of the other.
    classes = defaultdict(set); tests = set()
    for line in inventory.read_text().splitlines():
        fields = line.split('\t')
        if fields[0] == 'C' and len(fields) == 6:
            classes[fields[1]].add(Path(fields[5]).resolve())
        elif fields[0] == 'M' and len(fields) > 3 and fields[3]:
            tests.add(fields[1])
    if parsed.get('timeout') or parsed['exit_code'] and not classes:
        raise RuntimeError('Cannot inventory snapshot: '+str(inventory))
    return {path for c in tests for path in classes.get(c, ())}


def link_or_copy(source, target):
    """A scratch entry of its own without a second copy of the bytes."""
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def compile_snapshot(w, root, selected, part, cp, folder, *, compiler=None, full_suite=False, whole=None, selected_only=False, alone=False, tests=None, sources=None, helper_classes=None):
    """One retry sequence per root. Failed outputs are never supplied to a JVM.

    selected_only retains non-test helpers, and javac may discover referenced
    test sources from the scratch sourcepath. All removals are scratch-only.

    alone is selected_only for one generated file of a folder that holds other
    generated files: the file compiles with the folder's non-test helpers and
    without the other test files, as screening compiled it, into classes of its
    own. A declaration in another test file of the folder (a stand-in for a
    production class, a duplicate helper) then cannot change this file's
    compilation or the classes its tests load. The folder itself is the
    sourcepath, read only: a scratch copy is made only when a retry has to
    remove a source. tests and sources are the folder's test-file inventory
    and source listing, when the caller has them already.
    """
    if whole is not None:
        return whole
    root = root.resolve()
    part.mkdir(parents=True, exist_ok=True)
    scratch = root if alone else part/'sources'
    if not alone:
        shutil.copytree(root, scratch)
    all_sources = sorted(root.rglob('*.java')) if sources is None else sources
    chosen = set(all_sources)
    if alone or selected_only:
        if tests is None:
            tests = test_source_files(w, root, folder, part, helper_classes)
        picked = {p.resolve() for p in selected}
        # A file that is not there is a failure of its own compilation, not a
        # folder of helpers that compiled.
        chosen = set() if alone and not picked <= chosen else (chosen - tests) | picked
    # A file compiled alone is the full suite of a folder that holds no other test file.
    whole_root = chosen == set(all_sources) if alone else not selected_only
    removed = {}; attempts = []; classes = part/'classes-0'
    while chosen:
        number = len(attempts)
        classes = part/f'classes-{number}'; classes.mkdir()
        args = part/f'compile-{number}.sources'
        args.write_text('\n'.join(str(scratch/p.relative_to(root)) for p in sorted(chosen))+'\n')
        diagnostic_path = part/f'compile-{number}.errors.tsv'
        log = part/f'compile-{number}.txt'
        entry = ['-cp', str(helper_classes), 'SnapshotCompiler'] if helper_classes else [str(w.HELPERS/'SnapshotCompiler.java')]
        command = ['java', '-Xmx'+w.JVM['javac'], *helper_jvm(), *entry, str(args), str(diagnostic_path),
                   '-Xmaxerrs', '2147483647', '-cp', cp, '-sourcepath', str(scratch), '-d', str(classes)]
        result = w.execute(command, folder, log, w.TIMEOUTS['compile'])
        errors = {}
        for line in diagnostic_path.read_text().splitlines() if diagnostic_path.exists() else []:
            source, message = [base64.b64decode(v).decode() for v in line.split('\t')]
            if not source or not Path(source).is_relative_to(scratch):
                raise RuntimeError('Unmapped compiler diagnostic; see '+str(log))
            original = root/Path(source).relative_to(scratch)
            errors.setdefault(original, []).append(message)
        attempts.append({**result, 'sources':[str(p.relative_to(root)) for p in sorted(chosen)],
                         'removed': {str(p.relative_to(root)): ds for p, ds in errors.items()}})
        if result['exit_code'] == 0 and not result.get('timeout'):
            break
        shutil.rmtree(classes)
        if result.get('timeout') or not errors or any(not (scratch/p.relative_to(root)).exists() for p in errors):
            raise RuntimeError('Snapshot compilation failed without removable source errors; see '+str(log))
        for source, messages in errors.items():
            removed[str(source.relative_to(root))] = messages
            chosen.discard(source)
        if alone and not picked <= chosen:
            # The file itself failed. Its helpers alone are not its compilation.
            chosen = set()
            break
        if scratch == root:
            scratch = part/'sources'
            shutil.copytree(root, scratch, copy_function=link_or_copy)
        for source in errors:
            (scratch/source.relative_to(root)).unlink()
    if not chosen:
        classes.mkdir(exist_ok=True)
    last = attempts[-1] if attempts else dict(exit_code=0, log='', seconds=0)
    return classes, {**last, 'exit_code':0 if chosen else 1, 'strategy':STRATEGY,
                     'snapshot_full_suite':not removed and whole_root,
                     'source_count':len(chosen), 'removed':removed, 'attempts':attempts,
                     'source_root':str(root), 'compiled_source_root':str(scratch)}


def filtered_roots(exp, methods, work, excluded=()):
    """Copy source roots to scratch, excluding screened-out tests before parsing.

    Pool manifests and their source hashes stay untouched. Unscreened sources
    (helper classes/providers) remain available to javac and SourceInventory.
    """
    import shutil
    excluded = {(exp/p).resolve() for p in excluded}
    roots = {}
    result = []
    for test in methods:
        root = exp/test.get('source_root', str(Path(test['file']).parent))
        if root not in roots:
            target = work/str(len(roots))
            target.mkdir(parents=True, exist_ok=True)
            for source in root.rglob('*.java'):
                if source.resolve() not in excluded:
                    dest = target/source.relative_to(root)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, dest)
            roots[root] = target
        target = roots[root]
        result.append({**test, 'file':str((target/(exp/test['file']).relative_to(root)).relative_to(exp)),
                       'source_root':str(target.relative_to(exp))})
    return result
