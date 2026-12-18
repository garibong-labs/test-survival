"""control for JavaScript: run every frozen test at t once more, with per-test lines."""
from ...config import group_names
from ...denominators import finish_control
from ...io import read_json, write_json
from ...pipeline import log
from ..common import adapter as make_adapter, anchor_sha, run_group


def run(exp, config):
    adapter = make_adapter(exp, config)
    frozen = read_json(exp/'results/frozen-denominators.json')
    sha = anchor_sha(exp)
    production = adapter.production_files(adapter.root(0))
    records = {}
    for group in group_names(config):
        methods, _ = run_group(adapter, 0, group, frozen[group], 'control', production=production)
        write_json(exp/f'results/control/0-{group}.json', dict(index=0, sha=sha, group=group, execution='batch',
                                                              status='evaluated', methods=methods), compress=True)
        rows = {r['id']: r for r in frozen[group]}
        failures = [dict(id=m['id'], file=rows[m['id']]['file'], method=rows[m['id']]['title'], state=m['state'],
                         message=m.get('message', '')) for m in methods if m['state'] != 'pass']
        for failure in failures:
            failure['class'] = failure['file']
        records[group] = dict(requested=len(methods), passed=len(methods)-len(failures), failures=failures)
        log(exp, f'control: {group} {records[group]["passed"]}/{len(methods)} passed at t', config)
    excluded = finish_control(exp, config, records)
    return 'Control at t: '+', '.join(f'{g}={r["passed"]}/{r["requested"]}' for g, r in records.items()) + (f'; {excluded} excluded' if excluded else '')
