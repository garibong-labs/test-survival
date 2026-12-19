"""How many tests a run-time title adds: developer tests by run and by parsing, generated tests by pattern.

Developer units are named from the runs at t, so a loop that runs one test
body several times gives several units; generated units are counted by
parsing, so the same loop gives one unit with a pattern (see
`js.common.classify`). This record puts both numbers side by side without
running anything again:

- for a developer group, the units its files gave at t by run and the units
  the same files give by parsing, with the files where the two differ;
- for every group, its units with a pattern and the tests they matched at #0.
"""
from pathlib import Path

from ...config import group_names
from ...io import atomic_text, read_json, write_json
from ..common import dev_groups, frozen_rows, stem


def selected_files(exp, config, group, compared, rows):
    """The developer test files a group takes its units from, as scope selects them.

    A file whose run reported no unit (an empty loop, say) is still the
    group's file: its parsed units are part of the comparison although the
    group's denominator has none from it.
    """
    rule = next((g['denominator'] for g in config['dev']['groups'] if g['name'] == group), None)
    files = set(compared) | {r['file'] for r in rows}
    if rule == 'scope-targeted':
        stems = {stem(c['file']) for c in (read_json(Path(exp)/'population/scope.json') or {}).get('classes', [])}
        files = {f for f in files if stem(f) in stems} | {r['file'] for r in rows}
    return sorted(files)


def record(exp, config):
    exp = Path(exp)
    frozen = frozen_rows(exp, config)
    compared = (read_json(exp/'results/dev-at-t.json') or {}).get('run_and_parse')
    groups = {}
    for group in group_names(config):
        rows = frozen[group]
        entry = dict(denominator=len(rows))
        if group in dev_groups(config):
            files = selected_files(exp, config, group, compared or {}, rows)
            if compared is None:
                entry.update(by_run=None, by_parse=None, differing_files=None)
            else:
                pairs = {f: compared.get(f, dict(run=0, parse=0)) for f in files}
                entry.update(by_run=sum(p['run'] for p in pairs.values()), by_parse=sum(p['parse'] for p in pairs.values()),
                             differing_files=[dict(file=f, **p) for f, p in pairs.items() if p['run'] != p['parse']])
        raw = read_json(exp/f'results/raw/0-{group}.json') or {}
        judged = {m['id']: m for m in raw.get('methods', [])}
        patterned = [r for r in rows if r.get('patterns')]
        # A unit with patterns records `instances` whenever a test was bound to
        # it; a record without the field (also one written before `instances: 0`
        # was recorded) means no test matched.
        matched = [dict(id=r['id'], instances=judged[r['id']].get('instances', 0) if r['id'] in judged else None)
                   for r in patterned]
        entry.update(pattern_tests=len(patterned),
                     pattern_instances_at_0=sum(m['instances'] or 0 for m in matched) if raw else None,
                     pattern_units=matched)
        groups[group] = entry
    write_json(exp/'results/runtime-titles.json', dict(groups=groups))
    def cell(value):
        return '—' if value is None else str(value)
    lines = ['# Tests named at run time', '',
             'Developer tests are named from the run at t; generated tests are counted by parsing. '
             'A loop that runs one test body several times therefore gives a developer group several tests, '
             'and a generated group one test with a pattern that is judged by every test it matches.', '',
             '| Group | Tests in the denominator | Developer files: tests by run at t | Same files: tests by parsing | '
             'Files where the two differ | Tests with a pattern | Tests they matched at #0 |',
             '|---|---:|---:|---:|---|---:|---:|']
    for group, e in groups.items():
        differing = e.get('differing_files')
        files = '—' if differing is None else (', '.join(f'{d["file"]} ({d["run"]} by run, {d["parse"]} by parsing)'
                                                          for d in differing) or 'none')
        lines.append(f'| {group} | {e["denominator"]} | {cell(e.get("by_run"))} | {cell(e.get("by_parse"))} | {files} | '
                     f'{e["pattern_tests"]} | {cell(e["pattern_instances_at_0"])} |')
    atomic_text(exp/'results/runtime-titles.md', '\n'.join(lines)+'\n')
    return groups
