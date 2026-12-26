"""Shared pieces of the JavaScript stages: frozen tests, group runs, verdicts."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import re

from ..config import CHECKOUT_RULE, GENERATED_RULE, OUTSIDE_RULE, group_names
from ..io import read_json
from .adapter import JavaScriptAdapter

LOCKFILE_NAMES = ('package.json', 'package-lock.json', 'npm-shrinkwrap.json', 'pnpm-lock.yaml', 'yarn.lock')


def is_javascript(config):
    return config['project']['language'] == 'javascript'


def module_prefix(config):
    module = config['project']['module'].removeprefix('./').strip('/')
    return '' if module in ('', '.') else module+'/'


def is_source_path(config, path):
    """A repository path inside the configured production source folders."""
    prefix = module_prefix(config)
    if not path.startswith(prefix):
        return False
    relative = path[len(prefix):]
    js = config['javascript']
    return (any(relative.startswith(folder.rstrip('/')+'/') for folder in js['sources'])
            and relative.endswith(tuple(js['extensions'])) and not relative.endswith('.d.ts'))


def is_dependency_path(config, path):
    prefix = module_prefix(config)
    return path in {prefix+name for name in LOCKFILE_NAMES} or path in LOCKFILE_NAMES


def skip_reason(config, paths):
    """range.skip_untouched for JavaScript: main-sources watches sources and dependency files."""
    if config['range']['skip_untouched'] == 'none':
        return None
    if any(is_source_path(config, p) or is_dependency_path(config, p) for p in paths):
        return None
    return 'No changes under the source folders or to package.json or a lockfile'


def dev_groups(config):
    return [g['name'] for g in config['dev']['groups'] if g.get('frozen', True)]


def generator_groups(config):
    return [g['name'] for g in config['generators']]


def dev_test_files(exp, config):
    """Frozen developer test files of t, relative to the frozen test folder."""
    root = Path(exp)/'dev/js-tests-t'
    pattern = config['javascript']['test_pattern']
    return sorted(p.relative_to(root).as_posix() for p in root.glob(pattern)
                  if p.is_file() and 'node_modules' not in p.relative_to(root).parts)


def rewrite_imports(text, rewrites):
    """Replace module specifiers in require() and import forms; returns (text, count)."""
    total = 0
    for old, new in rewrites.items():
        pattern = r"""(require\(\s*|from\s+|import\(\s*|import\s+)(["'])"""+re.escape(old)+r"\2"
        text, n = re.subn(pattern, lambda m, new=new: m.group(1)+m.group(2)+new+m.group(2), text)
        total += n
    return text, total


def classify(expected, run):
    """Verdicts for the expected units of one group run.

    A reported test is bound to the counted test declared at the same line and
    column of the same file (the harness reports where each test was declared;
    `declared_at` refreshes the counted positions from the source that ran) when its
    title path fits that declaration: a literal title equal, a template title
    (`patterns`, one regular expression per title, so a substitution never
    reaches across suites) matching. So a loop's tests go to the loop's
    declaration and a literal test with the same title to its own, whichever
    the run reported first, also on one line. A test without a declaration position (a record from
    before lines were reported, or a test declared by a helper in another
    file) and an expected unit without one (developer units, named from the
    runs) are matched by id, and then by the patterns.

    A unit bound to one test takes its verdict. A unit bound to several (a
    loop) passes when all of them pass, otherwise it takes the first other
    state; its lines are theirs together and `instances` counts them.

    `ran` marks a unit bound to a test that ran to its end (the harness says so
    for each test; a test that a failing hook kept from running is reported as
    failed and did not run). Coverage reads it: the lines that ran outside
    every test count for the tests that ran in their process.

    A test of `ended` ran to its end, and the process exited early before its
    pass was confirmed: the harness gives no verdict and no lines for it. It is
    bound like a reported test and gives its unit `ran` and nothing else: the
    unit's state is the one of a unit no test is bound to (the crash), so
    whether a test ran does not depend on the verdict it would have had.

    A unit no test is bound to did not run. Its file failed to load
    (compile-fail), its process timed out or crashed (that state), or it is
    missing from a file that loaded (a hook failed or the run stopped early):
    it fails.
    """
    def fits(row, unit):
        if not row.get('patterns'):
            return unit.get('title') == row['title']
        titles = unit.get('titles') or unit['title'].split(' > ')
        return len(titles) == len(row['titles']) and all(
            (re.fullmatch(p, t) if p is not None else t == literal)
            for p, literal, t in zip(row['patterns'], row['titles'], titles))
    def ran(units):
        return {'ran': True} if any(u.get('ran', True) for u in units) else {}
    reported = dict(run['units'])
    for unit_id, unit in run.get('ended', {}).items():
        reported.setdefault(unit_id, dict(unit, withheld=True))
    bound = {row['id']: [] for row in expected}
    taken = set()
    declared = {}
    for row in expected:
        if row.get('line'):
            declared.setdefault((row['file'], row['line'], row.get('column')), []).append(row)
    for unit_id, unit in reported.items():
        rows = [r for r in declared.get((unit.get('file'), unit.get('line'), unit.get('column')), []) if fits(r, unit)]
        if rows:
            bound[next((r for r in rows if r['id'] == unit_id), rows[0])['id']].append(unit)
            taken.add(unit_id)
    def free(row, unit_id):
        unit = reported[unit_id]
        return unit_id not in taken and (not row.get('line') or unit.get('line') is None)
    ids = {row['id'] for row in expected}
    for row in expected:
        if bound[row['id']]:
            continue
        if row['id'] in reported and free(row, row['id']):
            bound[row['id']].append(reported[row['id']])
            taken.add(row['id'])
    for row in expected:
        if not bound[row['id']] and row.get('patterns'):
            bound[row['id']] = [u for i, u in reported.items()
                                if i not in ids and free(row, i) and u.get('file') == row['file'] and fits(row, u)]
    methods = []
    for row in expected:
        # Only tests with a verdict judge the unit; a withheld one adds `ran` below.
        withheld = [u for u in bound[row['id']] if u.get('withheld')]
        units = [u for u in bound[row['id']] if not u.get('withheld')]
        if len(units) == 1 and not row.get('patterns'):
            unit = units[0]
            methods.append(dict(id=row['id'], state=unit['state'], message=unit.get('message', ''), lines=unit.get('lines') or [],
                                **ran([unit])))
        elif units:
            failing = next((u for u in units if u['state'] != 'pass'), None)
            lines, seen = [], set()
            for u in units:
                for line in u.get('lines') or []:
                    if tuple(line) not in seen:
                        seen.add(tuple(line)); lines.append(line)
            methods.append(dict(id=row['id'], state=failing['state'] if failing else 'pass', instances=len(units),
                                message=f"{failing['id']}: {failing.get('message', '')}" if failing else '', lines=lines,
                                **ran(units)))
        elif row['file'] in run['load_errors']:
            methods.append(dict(id=row['id'], state='compile-fail', message=run['load_errors'][row['file']]))
        elif row['file'] in run['timeouts']:
            methods.append(dict(id=row['id'], state='timeout', message='the test process timed out'))
        elif row['file'] in run['crashes']:
            methods.append(dict(id=row['id'], state='error', message=run['crashes'][row['file']]))
        else:
            methods.append(dict(id=row['id'], state='fail', message='not executed: a hook failed or the run stopped early', lines=[]))
        if row.get('patterns') and not units:
            methods[-1]['instances'] = 0
        if withheld:
            methods[-1]['ran'] = True
    return methods


def group_files(exp, config, group, rows):
    """{relative path: source path} of the files a group's units live in."""
    files = sorted({row['file'] for row in rows})
    if group in dev_groups(config):
        return {f: Path(exp)/'dev/js-tests-t'/f for f in files}
    return {f: Path(exp)/'generated'/group/f for f in files}


def measurement_key(adapter, sha, group, rows):
    """Fingerprint of what a saved measurement of a group at a commit depends on.

    The commit, the package folder and build setting, the frozen unit ids, the content of the group's test files (for
    developer groups the whole frozen tree and the anchor), the
    runner, the harness and its pinned packages, the JavaScript settings, the
    per-test timeout (survival.test_timeout as well when it is set), the rule that a run leaves the checkout as the build left it, the rule that the lines that run
    outside every test are kept and, for a generated group, the rule that its files run alone. A saved row with another
    key is measured again.
    """
    from .adapter import RUNTIME, RUNTIME_FILES
    exp, config = adapter.exp, adapter.config
    digest = hashlib.sha256()

    def part(value):
        data = value if isinstance(value, bytes) else json.dumps(value, sort_keys=True).encode()
        digest.update(len(data).to_bytes(8, 'big')+data)

    developer = group in dev_groups(config)
    limit = config['survival'].get('test_timeout')
    part(dict(sha=sha, group=group, ids=[r['id'] for r in rows],
              runner=config['javascript']['dev_runner'] if developer else 'mocha',
              **({} if developer else {'generated_rule': GENERATED_RULE}), checkout_rule=CHECKOUT_RULE,
              outside_rule=OUTSIDE_RULE,
              project=dict(module=config['project']['module'], build=config['project']['build']),
              javascript=config['javascript'], timeouts=config['runner']['timeouts'],
              **({} if limit is None else {'test_timeout': limit}),
              universe=config['coverage'].get('universe')))
    if group in dev_groups(config):
        # Developer tests run from the whole frozen tree (helpers, fixtures) with
        # the anchor's dependencies.
        part(dict(tree=adapter.frozen_tests_digest(), anchor=read_json(Path(exp)/'results/anchor.json', {}).get('sha')))
    for relative, source in sorted(group_files(exp, config, group, rows).items()):
        part(relative)
        part(Path(source).read_bytes() if Path(source).is_file() else b'')
    for name in RUNTIME_FILES:
        part((RUNTIME/name).read_bytes())
    return digest.hexdigest()


def run_group(adapter, index, group, rows, label, *, coverage=True, production=None, restored=(), test_timeout=None):
    """Run one group's units at a commit; returns (methods, run).

    The checkout is put back as its build left it before anything is read from
    it: a run that was stopped can have left a file of the package removed, and
    the production files are listed from the checkout. `restored` is what the
    caller put back itself before it listed them; with what is put back here it
    opens the run's `restored`. `test_timeout` is the test limit
    of the run when that is not runner.timeouts.test_class (adapter.run_tests).
    """
    exp, config = adapter.exp, adapter.config
    files = group_files(exp, config, group, rows)
    left = sorted({*restored, *adapter.restore_tree(index)})
    if group in dev_groups(config):
        base = adapter.place_dev_tests(index)
        runner = config['javascript']['dev_runner']
        ui = config['javascript']['dev_mocha_ui']
        paths = [base/f for f in files]
        # As the project's own command runs them; node-tap files run alone anyway.
        alone = False
    else:
        base, placed = adapter.place_generated(index, group, files)
        runner, ui = 'mocha', 'bdd'
        paths = [placed[f] for f in files]
        alone = True
    if production is None:
        production = adapter.production_files(adapter.root(index))
    expected = declared_at(rows, dict(zip(files, paths)), runner)
    run = adapter.run_tests(index, f'{label}/{index}-{group}', runner, base, paths, production, coverage=coverage, ui=ui, alone=alone,
                            test_timeout=test_timeout)
    if left:
        run['restored'].insert(0, dict(file=None, paths=left))
    return classify(expected, run), run


def declared_at(rows, paths, runner):
    """Rows with the declaration positions of the source files that run.

    A counted position comes from the source when the population was frozen;
    the file that runs can differ (an edited file is measured again). Each
    counted test takes the position its id has in the current source, or none
    when the id is no longer there (it is then matched by id and pattern).
    Developer rows named from runs carry no position and are left as they are.
    """
    from .stages.population import units
    current = {}
    for file in {r['file'] for r in rows if r.get('line')}:
        path = paths.get(file)
        text = Path(path).read_text(errors='replace') if path is not None and Path(path).is_file() else ''
        current[file] = {u['id']: (u['line'], u['column']) for u in units(file, text, runner)}
    refreshed = []
    for row in rows:
        if row.get('line'):
            row = {k: v for k, v in row.items() if k not in ('line', 'column')}
            if row['id'] in current[row['file']]:
                row['line'], row['column'] = current[row['file']][row['id']]
        refreshed.append(row)
    return refreshed


def frozen_rows(exp, config):
    from ..denominators import frozen_population
    frozen = frozen_population(exp, config)
    return {g: frozen[g] for g in group_names(config)}


def adapter(exp, config):
    return JavaScriptAdapter(exp, config)


def stem(path):
    name = PurePosixPath(path).name
    for suffix in ('.test', '.spec'):
        for ext in ('.js', '.mjs', '.cjs', '.ts'):
            if name.endswith(suffix+ext):
                return name[:-len(suffix+ext)]
    return name.rsplit('.', 1)[0]


def anchor_sha(exp):
    return read_json(Path(exp)/'results/anchor.json')['sha']
