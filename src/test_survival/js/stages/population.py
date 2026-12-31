"""Generated JavaScript populations: every test call, counted by parsing at the end of generate.

Nothing here loads or runs a test. Each test call (`it`, `test`, `specify`)
with the titles of its enclosing suites (`describe`, `context`, `suite`) gives
the test's identity as Mocha reports it, `<file>::<suite> > ... > <test>`. A
file without a test call is uncountable and listed in the round's funnel.
Survive judges every counted test from t (index 0), so a test whose file does
not load, or that does not pass there, counts as broken at #0.
"""
from pathlib import Path

from ...io import atomic_text, read_json, write_csv, write_json
from ...pipeline import log
from ...rules.matching import subsample
from ..common import dev_groups
from ..generators.jsast import test_paths


def round_files(exp, group, directory):
    root = Path(exp)/'generated'/group
    return sorted(p.relative_to(root).as_posix() for p in (directory/'sources').rglob('*')
                  if p.is_file() and p.suffix in ('.js', '.cjs', '.mjs'))


def units(file, text, runner='mocha'):
    """The tests a run of the file can report, with the ids the harness gives them.

    `line` and `column` are the position of the test's declaration, which the
    harness reports with every test it runs. A test whose title path has a template substitution also gets `titles`
    (the path) and `patterns` (per title, the regular expression a reported
    title at that depth must match, or null for a literal title). Survive
    judges it by every reported test of the file whose title path matches.
    """
    seen, rows = {}, []
    for entry in test_paths(text, runner):
        titles = entry['titles']
        base = file+'::'+' > '.join(titles)
        seen[base] = seen.get(base, 0)+1
        row = dict(id=base if seen[base] == 1 else f'{base} #{seen[base]}', file=file, title=' > '.join(titles),
                   line=entry['line'], column=entry['column'])
        if any(entry['patterns']):
            row.update(titles=titles, patterns=entry['patterns'])
        rows.append(row)
    return rows


def count_round(exp, config, generator, directory, kept, files=None):
    """Count a round's generated tests; return (kept, funnel).

    `files` are the files this round's generation returned. Other files left in
    the round's sources folder (for example from a module no longer in scope)
    are not counted.
    """
    group = generator['name']
    root = Path(exp).resolve()/'generated'/group
    present = round_files(exp, group, directory)
    if files is not None:
        allowed = {Path(f).resolve().relative_to(root).as_posix() for f in files}
        files = [f for f in present if f in allowed]
    else:
        files = present
    counted = {f: units(f, (root/f).read_text(errors='replace')) for f in files}
    rows = [dict(row, round=directory.name) for f in files for row in counted[f]]
    known = {row['id'] for row in kept}
    kept = [*kept, *(row for row in rows if row['id'] not in known)]
    uncountable = [f for f in files if not counted[f]]
    funnel = dict(files=len(files), files_with_tests=len(files)-len(uncountable), tests=len(rows), kept=len(rows),
                  uncountable=uncountable)
    write_json(directory/'population.json', dict(funnel=funnel, kept=rows, files=files))
    log(exp, f'generate: {group} {directory.name}: {len(rows)} tests counted in {len(files)} files', config)
    return kept, funnel


def generated_files(exp, directory):
    """The files a round's generation returned, from its generation.json; None without one."""
    record = read_json(directory/'generation.json')
    if record is None:
        return None
    if isinstance(record, dict):
        return [Path(exp)/f for f in record.get('files', [])]
    return [Path(exp)/r['file'] for r in record if r.get('file')]


def generated(exp, config):
    """Whether every generator group has finished generating."""
    return all((read_json(Path(exp)/'generated'/g['name']/'rounds.json') or {}).get('stopped') for g in config['generators'])


def freeze(exp, config):
    """Fix every group's denominator: developer groups from scope, generated groups from the counted tests.

    With `population.matching: subsample-to-dev` a generated group with more
    tests than the first configured developer group keeps a fixed sample of that size, as
    for Java. The sample is drawn before any test runs, and each round's
    population.json keeps the full count.
    """
    frozen = {}
    developer = read_json(exp/'dev/js-dev-units.json')
    for name in dev_groups(config):
        frozen[name] = developer[name]
    rows, sampled = [], []
    lines = ['# Generated tests counted at t', '', '| Group | Round | Files | Files with tests | Tests |', '|---|---|---:|---:|---:|']
    for generator in config['generators']:
        name = generator['name']
        record = read_json(exp/'generated'/name/'rounds.json')
        if record is None:
            raise RuntimeError(f'{name}: no generation record; run the generate stage')
        kept = []
        for entry in record['rounds']:
            directory = exp/'generated'/name/entry['directory']
            counted = read_json(directory/'population.json')
            if counted is None:
                # A round generated before tests were counted here: its
                # generation record, not its sources folder, lists its files.
                count_round(exp, config, generator, directory, [], files=generated_files(exp, directory))
                counted = read_json(directory/'population.json')
            known = {r['id'] for r in kept}
            kept.extend(r for r in counted['kept'] if r['id'] not in known)
            f = counted['funnel']
            lines.append(f'| {name} | {entry["directory"]} | {f["files"]} | {f["files_with_tests"]} | {f["tests"]} |')
        counted_tests = len(kept)
        if config['population']['matching'] == 'subsample-to-dev':
            # The first configured group, also when it is not frozen, as for Java and dev-denominator.csv.
            kept = subsample(kept, len(developer[config['dev']['groups'][0]['name']]), name)
        if len(kept) < counted_tests:
            sampled.append(f'- {name}: {len(kept)} of {counted_tests} counted tests kept (`population.matching: subsample-to-dev`)')
        frozen[name] = [dict(id=r['id'], file=r['file'], title=r['title'], **{k: r[k] for k in ('line', 'column', 'titles', 'patterns') if r.get(k)})
                        for r in kept]
        rows.extend(dict(group=name, file=r['file'], title=r['title'], round=r['round']) for r in kept)
    write_json(exp/'results/frozen-denominators.json', frozen)
    write_csv(exp/'results/llm-tests.csv', rows, ['group', 'file', 'title', 'round'])
    if sampled:
        lines += ['', *sampled]
    atomic_text(exp/'population/funnel.md', '\n'.join(lines)+'\n')
    return 'Frozen: '+', '.join(f'{g}={len(r)}' for g, r in frozen.items())
