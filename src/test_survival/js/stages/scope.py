"""scope for JavaScript: pick production modules, and find the developer tests at t.

A module is a production source file; its focal methods are its top-level
functions. Developer tests are frozen at t and run there `dev.stable_runs`
times; every test a run reports enters the denominator, whether it passed or
not. Survive judges them from t (index 0) like the generated tests.
"""
from collections import Counter

from ...io import atomic_text, read_json, write_csv, write_json
from ...pipeline import log
from ..common import adapter as make_adapter, dev_test_files, module_prefix, stem
from .population import units


def candidates(exp, config, adapter):
    root = adapter.root(0)
    files = adapter.production_files(root)
    inventory = adapter.universe(0, files)
    prefix = module_prefix(config)
    changes = Counter()
    for paths in read_json(exp/'results/commit-paths.json').values():
        for path in set(paths):
            if path.startswith(prefix):
                changes[path[len(prefix):]] += 1
    rows = []
    for file in files:
        info = inventory['files'].get(file)
        if info is None:
            continue
        functions = info['functions']
        rows.append({'class': file, 'file': file, 'm': len(functions), 'c': changes[file],
                     'functions': [f['name'] for f in functions],
                     'exports': {f['name']: f['exported'] for f in functions if f['exported']},
                     'executable_lines': len(info['lines'])})
    return rows, inventory['errors']


def select(config, rows, dev_files):
    scope = config['scope']
    rule = scope['rule']
    if rule == 'explicit':
        known = {r['file']: r for r in rows}
        missing = [c for c in scope['classes'] if c not in known]
        if missing:
            raise RuntimeError('scope.classes: not production files at the anchor: '+', '.join(missing))
        return [known[c] for c in scope['classes']]
    eligible = [r for r in rows if r['m'] >= scope['min_methods']]
    if rule == 'dedicated-test':
        stems = {stem(f) for f in dev_files}
        eligible = [r for r in eligible if stem(r['file']) in stems]
    if rule == 'all-eligible':
        return eligible
    key = (lambda r: (-r['c'], -r['m'], r['file'])) if scope['rank_by'] == 'change-count' else (lambda r: (-r['m'], -r['c'], r['file']))
    chosen = sorted(eligible, key=key)[:scope['max_classes']]
    if len(chosen) < scope['min_classes']:
        raise RuntimeError(f'scope: {len(chosen)} modules qualify; scope.min_classes is {scope["min_classes"]}')
    return chosen


def developer_units(exp, config, adapter):
    """Run t's developer tests stable_runs times; keep every test a run reports.

    Tests are named from the runs, not by parsing, because a node-tap test's
    subtests exist only once it runs."""
    files = dev_test_files(exp, config)
    base = adapter.place_dev_tests(0)
    runner = config['javascript']['dev_runner']
    runs = []
    production = adapter.production_files(adapter.root(0))
    for number in range(config['dev']['stable_runs']):
        result = adapter.run_tests(0, f'scope/dev-run-{number+1}', runner, base, [base/f for f in files], production,
                                   coverage=False, ui=config['javascript']['dev_mocha_ui'])
        runs.append(result)
        log(exp, f'scope: developer run {number+1}/{config["dev"]["stable_runs"]}: '
                 f'{sum(u["state"] == "pass" for u in result["units"].values())} passing tests', config)
    seen = {}
    for result in runs:
        for unit in result['units'].values():
            seen.setdefault(unit['id'], dict(id=unit['id'], file=unit['file'], title=unit['title'], states=[]))
    for result in runs:
        for unit_id, row in seen.items():
            unit = result['units'].get(unit_id)
            row['states'].append(unit['state'] if unit else 'missing')
    reported = [dict(id=r['id'], file=r['file'], title=r['title']) for r in seen.values()]
    unstable = [r for r in seen.values() if not all(s == 'pass' for s in r['states'])]
    load_errors = {}
    for result in runs:
        load_errors.update(result['load_errors'])
    # A file no run reported a test from (it failed to load, crashed or timed
    # out before any test ended) is counted by parsing, as generated files are,
    # so its tests stay in the denominator and count as broken at #0.
    with_units = {r['file'] for r in reported}
    silent = sorted(f for f in files if f not in with_units and any(
        f in r['load_errors'] or f in r['timeouts'] or f in r['crashes'] for r in runs))
    parsed = {f: units(f, (base/f).read_text(errors='replace'), runner) for f in silent}
    reported += [row for f in silent for row in parsed[f]]
    # The same files counted by the generated-test rule (parsing), to show
    # how many tests a loop or a run-time title adds when named from a run.
    by_run = Counter(r['file'] for r in seen.values())
    compared = {f: dict(run=by_run.get(f, 0), parse=len(parsed[f]) if f in parsed else
                        len(units(f, (base/f).read_text(errors='replace'), runner))) for f in files}
    write_json(exp/'results/dev-at-t.json', dict(runs=len(runs), observed=len(seen),
                                                 passing_every_run=len(seen)-len(unstable),
                                                 not_passing_every_run=unstable, load_errors=load_errors,
                                                 counted_by_parse={f: len(parsed[f]) for f in silent},
                                                 run_and_parse=compared))
    return reported


def run(exp, config):
    adapter = make_adapter(exp, config)
    # The modules and the developer tests are read from the checkout of t as its build left it.
    adapter.restore_tree(0)
    rows, errors = candidates(exp, config, adapter)
    write_json(exp/'population/js-modules-t.json', dict(modules=rows, parse_errors=errors))
    dev_files = dev_test_files(exp, config)
    chosen = select(config, rows, dev_files)
    write_json(exp/'population/scope.json', dict(rule=config['scope']['rule'], classes=chosen))
    lines = ['# Scope', '', 'Modules are production source files at t; focal methods are their top-level functions.', '',
             '| Module | Functions | Commits changing it | Executable lines |', '|---|---:|---:|---:|']
    lines += [f'| {r["file"]} | {r["m"]} | {r["c"]} | {r["executable_lines"]} |' for r in chosen]
    atomic_text(exp/'population/scope.md', '\n'.join(lines)+'\n')
    reported = developer_units(exp, config, adapter)
    stems = {stem(r['file']) for r in chosen}
    groups = {}
    for group in config['dev']['groups']:
        if group['denominator'] == 'scope-targeted':
            groups[group['name']] = [u for u in reported if stem(u['file']) in stems]
        else:
            groups[group['name']] = list(reported)
    write_json(exp/'dev/js-dev-units.json', groups)
    first = config['dev']['groups'][0]['name']
    write_csv(exp/'dev/dev-denominator.csv', [{'class': u['file'], 'method': u['title'], 'kind': 'test'} for u in groups[first]],
              ['class', 'method', 'kind'])
    for name, units in groups.items():
        write_csv(exp/f'dev/{name}-denominator.csv', [{'class': u['file'], 'method': u['title'], 'kind': 'test'} for u in units],
                  ['class', 'method', 'kind'])
    return f'{len(chosen)} modules; developer tests passing at t: ' + ', '.join(f'{g}={len(u)}' for g, u in groups.items())
