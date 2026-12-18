"""screen for JavaScript: keep generated tests that pass at t in every screening run."""
from pathlib import Path

from ...io import atomic_text, read_json, write_csv, write_json
from ...pipeline import log
from ..common import adapter as make_adapter, dev_groups


def round_files(exp, group, directory):
    root = Path(exp)/'generated'/group
    return sorted(p.relative_to(root).as_posix() for p in (directory/'sources').rglob('*')
                  if p.is_file() and p.suffix in ('.js', '.cjs', '.mjs'))


def screen_round(exp, config, generator, directory, kept, files=None):
    """Run a round's files at t `screen.stable_runs` times; return (kept, funnel).

    `files` are the files this round's generation returned. Other files left in
    the round's sources folder (for example from a module no longer in scope)
    are not screened.
    """
    adapter = make_adapter(exp, config)
    group = generator['name']
    root = Path(exp).resolve()/'generated'/group
    present = round_files(exp, group, directory)
    if files is not None:
        allowed = {Path(f).resolve().relative_to(root).as_posix() for f in files}
        files = [f for f in present if f in allowed]
    else:
        files = present
    runs = []
    if files:
        production = adapter.production_files(adapter.root(0))
        for number in range(config['screen']['stable_runs']):
            base, placed = adapter.place_generated(0, group, {f: Path(exp)/'generated'/group/f for f in files})
            runs.append(adapter.run_tests(0, f'screen/{group}-{directory.name}-run-{number+1}', 'mocha', base,
                                          [placed[f] for f in files], production, coverage=False))
    loaded = [f for f in files if runs and f not in runs[0]['load_errors']]
    observed = {}
    for result in runs:
        for unit in result['units'].values():
            observed.setdefault(unit['id'], dict(id=unit['id'], file=unit['file'], title=unit['title'], round=directory.name))
    stable = [row for unit_id, row in observed.items()
              if all(r['units'].get(unit_id, {}).get('state') == 'pass' for r in runs)]
    known = {row['id'] for row in kept}
    kept = [*kept, *(row for row in stable if row['id'] not in known)]
    funnel = dict(files=len(files), compiled=len(loaded), tests=len(observed), passing=len(stable), kept=len(stable))
    write_json(directory/'screen.json', dict(funnel=funnel, kept=stable,
                                             load_errors=runs[0]['load_errors'] if runs else {},
                                             states={u: [r['units'].get(u, {}).get('state', 'missing') for r in runs] for u in observed}))
    log(exp, f'screen: {group} {directory.name}: {len(loaded)}/{len(files)} files load, {len(stable)}/{len(observed)} tests pass every run', config)
    return kept, funnel


def run(exp, config):
    frozen = {}
    developer = read_json(exp/'dev/js-dev-units.json')
    for name in dev_groups(config):
        frozen[name] = developer[name]
    rows = []
    lines = ['# Generated tests kept at t', '', '| Group | Round | Files | Loaded | Tests | Kept |', '|---|---|---:|---:|---:|---:|']
    for generator in config['generators']:
        name = generator['name']
        record = read_json(exp/'generated'/name/'rounds.json')
        if record is None:
            raise RuntimeError(f'{name}: no generation record; run the generate stage')
        kept = []
        for entry in record['rounds']:
            screened = read_json(exp/'generated'/name/entry['directory']/'screen.json')
            known = {r['id'] for r in kept}
            kept.extend(r for r in screened['kept'] if r['id'] not in known)
            f = screened['funnel']
            lines.append(f'| {name} | {entry["directory"]} | {f["files"]} | {f["compiled"]} | {f["tests"]} | {f["kept"]} |')
        frozen[name] = [dict(id=r['id'], file=r['file'], title=r['title']) for r in kept]
        rows.extend(dict(group=name, file=r['file'], title=r['title'], round=r['round']) for r in kept)
    write_json(exp/'results/frozen-denominators.json', frozen)
    write_csv(exp/'results/llm-tests.csv', rows, ['group', 'file', 'title', 'round'])
    atomic_text(exp/'population/funnel.md', '\n'.join(lines)+'\n')
    return 'Frozen: '+', '.join(f'{g}={len(r)}' for g, r in frozen.items())
