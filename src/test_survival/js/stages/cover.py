"""cover for JavaScript: line maps from the per-test lines that survive saved.

No test runs here. At each coverage index the executable line universe is
computed from the source text (statement start lines of the scope files, or of
every production file with coverage.universe: production). A group is its
tests that pass at t. A line is covered by a group when one of those tests
that ran at the index executed it, and covered "passing" when one passing
there did. A test that does not pass at t brings no line.

A line that ran outside every test (while the test files and the package
loaded, in a hook) is no test's line. It is covered by the group when a test
ran to its end in the process it ran in, and covered "passing" when a test of
that process passed: `outside` of a survive row lists such lines with the test
files of their processes (rules/coverage.py outside_lines).
"""
from ...config import group_names
from ...denominators import followed_population
from ...io import read_csv, read_json, result_exists, write_csv, write_json
from ...pipeline import log
from ...report import per_test
from ...rules.commits import coverage_indices
from ...rules.coverage import outside_lines
from ...rules.survival import NOT_RUN
from ...stages.cover import aggregate, changed_lines
from ...stages.survive import skipped_commits
from ..common import adapter as make_adapter, module_prefix


def line_maps(exp, config, adapter, index, files, groups, followed):
    universe = adapter.universe(index, files)
    coordinates = sorted((file, line) for file, info in universe['files'].items() for line in info['lines'])
    known = set(coordinates)
    for group in groups:
        raw = read_json(exp/f'results/raw/{index}-{group}.json')
        members = {row['id'] for row in followed[group]}
        covered, passing = set(), set()
        for method in raw['methods']:
            if method['id'] not in members or method['state'] in NOT_RUN:
                continue
            lines = {tuple(line) for line in method.get('lines', [])} & known
            covered |= lines
            if method['state'] == 'pass':
                passing |= lines
        outside, outside_passing = outside_lines(raw, followed[group])
        covered |= outside & known
        passing |= outside_passing & known
        write_json(exp/f'results/raw-coverage/{index}-{group}.json',
                   dict(index=index, group=group, status='evaluated', execution='batch', files=sorted(universe['files']),
                        parse_errors=universe['errors'], universe=[list(c) for c in coordinates]), compress=True)
        write_csv(exp/f'results/coverage/{index}-{group}-lines.csv',
                  [dict(file=f, line=n, covered='yes' if (f, n) in covered else 'no',
                        covered_passing='yes' if (f, n) in passing else 'no') for f, n in coordinates],
                  ['file', 'line', 'covered', 'covered_passing'], compress=True)
    return known


def run(exp, config):
    adapter = make_adapter(exp, config)
    groups = group_names(config)
    commits = read_csv(exp/'results/commits.csv')
    skipped = skipped_commits(exp, config, commits)
    indices, aliases = coverage_indices(commits, skipped, config['coverage'])
    production = config['coverage'].get('universe') == 'production'
    if production:
        measured = (int(r['index']) for r in read_csv(exp/'results/survival.csv') if r['evaluated'] == 'yes')
        indices.update((0, max(measured, default=0)))
    prefix = module_prefix(config)
    if config['coverage']['changed_line']:
        folders = [prefix+folder.rstrip('/') for folder in config['javascript']['sources']]
        for row in commits:
            if row['changes-src-main'] != 'yes':
                continue
            i, sha = int(row['index']), row['sha']
            parent = adapter.git('rev-parse', sha+'^1')
            diff = adapter.git('diff', '--no-ext-diff', '--find-renames', '-U0', parent, sha, '--', *folders)
            pre, post = changed_lines(diff, config['project']['module'])
            write_json(exp/f'results/changes/{i}.json', dict(index=i, sha=sha, parent=parent, pre_image=pre, post_image=post, diff=diff))
    write_json(exp/'results/coverage-index-aliases.json', aliases)
    write_csv(exp/'results/coverage-commits.csv', [dict(index=i) for i in sorted(indices)], ['index'])
    scope_files = [r['file'] for r in read_json(exp/'population/scope.json')['classes']]
    followed = followed_population(exp, config)
    universes = {}
    for i in sorted(indices):
        if i and read_json(exp/f'results/builds/{i}.json', {}).get('build') != 'ok':
            continue
        if not all(result_exists(exp/f'results/raw/{i}-{g}.json') for g in groups):
            continue
        adapter.restore_tree(i)
        root = adapter.root(i)
        files = adapter.production_files(root) if production else [f for f in scope_files if (root/f).is_file()]
        universes[i] = line_maps(exp, config, adapter, i, files, groups, followed)
        log(exp, f'cover: {i} recorded', config)
    # Keep only executable coordinates in the stored changed-line images.
    for row in commits:
        i = int(row['index'])
        path = exp/f'results/changes/{i}.json'
        if not path.exists():
            continue
        change = read_json(path)
        for key, image_index in (('pre_image', i-1), ('post_image', i)):
            image_index = aliases.get(str(image_index), image_index)
            if image_index in universes:
                universe = universes[image_index]
                change[key] = {f: [n for n in ns if (f, n) in universe] for f, ns in change[key].items()}
        write_json(path, change)
    result = aggregate(exp, config)
    per_test.build(exp, config)
    return f'{result["coverage_indices"]} coverage indices; {result["production_changes"]} production changes'
