"""Shared pieces of the JavaScript stages: frozen tests, group runs, verdicts."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import re

from ..config import group_names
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

    A unit whose file failed to load did not run (compile-fail). A unit missing
    from a file that loaded did not run either (a hook failed or the run
    stopped early): it fails. A file whose own process timed out or crashed
    gives its missing units that state.

    A unit with `patterns` (a title built at run time) not reported under its
    own id is judged by the reported tests of its file, not expected under
    their own ids, whose title path has the same depth and matches it title by
    title (a literal title equal, a template title matching its pattern, so a
    substitution never reaches across suites): it passes when all of them pass,
    otherwise it takes the first other state, and its lines are theirs
    together. Two such units whose patterns match the same tests (two loops
    with the same title template) share them, since the run cannot tell which
    loop reported which.
    """
    ids = {row['id'] for row in expected}
    matched = {}
    for row in expected:
        if row.get('patterns') and row['id'] not in run['units']:
            wanted = [(re.compile(p) if p is not None else None, t) for p, t in zip(row['patterns'], row['titles'])]
            def fits(unit):
                titles = unit.get('titles') or unit['title'].split(' > ')
                return len(titles) == len(wanted) and all(
                    (regex.fullmatch(title) if regex is not None else title == literal)
                    for (regex, literal), title in zip(wanted, titles))
            matched[row['id']] = [u for i, u in run['units'].items()
                                  if i not in ids and u.get('file') == row['file'] and fits(u)]
    methods = []
    for row in expected:
        unit = run['units'].get(row['id'])
        if unit is not None:
            methods.append(dict(id=row['id'], state=unit['state'], message=unit.get('message', ''), lines=unit.get('lines') or []))
        elif matched.get(row['id']):
            units = matched[row['id']]
            failing = next((u for u in units if u['state'] != 'pass'), None)
            lines, seen = [], set()
            for u in units:
                for line in u.get('lines') or []:
                    if tuple(line) not in seen:
                        seen.add(tuple(line)); lines.append(line)
            methods.append(dict(id=row['id'], state=failing['state'] if failing else 'pass', instances=len(units),
                                message=f"{failing['id']}: {failing.get('message', '')}" if failing else '', lines=lines))
        elif row['file'] in run['load_errors']:
            methods.append(dict(id=row['id'], state='compile-fail', message=run['load_errors'][row['file']]))
        elif row['file'] in run['timeouts']:
            methods.append(dict(id=row['id'], state='timeout', message='the test process timed out'))
        elif row['file'] in run['crashes']:
            methods.append(dict(id=row['id'], state='error', message=run['crashes'][row['file']]))
        else:
            methods.append(dict(id=row['id'], state='fail', message='not executed: a hook failed or the run stopped early', lines=[]))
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
    runner, the harness and its pinned packages, the JavaScript settings and the
    per-test timeout. A saved row with another key is measured again.
    """
    from .adapter import RUNTIME, RUNTIME_FILES
    exp, config = adapter.exp, adapter.config
    digest = hashlib.sha256()

    def part(value):
        data = value if isinstance(value, bytes) else json.dumps(value, sort_keys=True).encode()
        digest.update(len(data).to_bytes(8, 'big')+data)

    part(dict(sha=sha, group=group, ids=[r['id'] for r in rows],
              runner=config['javascript']['dev_runner'] if group in dev_groups(config) else 'mocha',
              project=dict(module=config['project']['module'], build=config['project']['build']),
              javascript=config['javascript'], timeouts=config['runner']['timeouts'],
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


def run_group(adapter, index, group, rows, label, *, coverage=True, production=None):
    """Run one group's units at a commit; returns (methods, run)."""
    exp, config = adapter.exp, adapter.config
    files = group_files(exp, config, group, rows)
    if group in dev_groups(config):
        base = adapter.place_dev_tests(index)
        runner = config['javascript']['dev_runner']
        paths = [base/f for f in files]
    else:
        base, placed = adapter.place_generated(index, group, files)
        runner = 'mocha'
        paths = [placed[f] for f in files]
    if production is None:
        production = adapter.production_files(adapter.root(index))
    run = adapter.run_tests(index, f'{label}/{index}-{group}', runner, base, paths, production, coverage=coverage)
    return classify(rows, run), run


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
