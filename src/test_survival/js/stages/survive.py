"""survive for JavaScript: judge every frozen test at t and at every evaluated commit."""
from ...config import group_names
from ...io import read_csv, read_json, result_exists, write_csv, write_json
from ...pipeline import log
from ...runner.dispatch import dispatch
from ...stages.survive import aggregate, skipped_commits
from . import runtime_titles
from ..common import adapter as make_adapter, anchor_sha, frozen_rows, measurement_key, run_group


def run(exp, config):
    adapter = make_adapter(exp, config)
    frozen = frozen_rows(exp, config)
    groups = group_names(config)
    commits = read_csv(exp/'results/commits.csv')
    skipped = skipped_commits(exp, config, commits)
    write_csv(exp/'results/skipped-commits.csv', [dict(index=r['index'], sha=r['sha'], reason=skipped[int(r['index'])])
                                                  for r in commits if int(r['index']) in skipped], ['index', 'sha', 'reason'])
    for row in commits:
        if int(row['index']) in skipped:
            for group in groups:
                write_json(exp/f'results/raw/{row["index"]}-{group}.json', dict(index=int(row['index']), sha=row['sha'], group=group,
                                                                                  phase='A', status='skipped-untouched'), compress=True)
    # The anchor t is the first measured index: a test that does not pass
    # there counts as broken at index 0 (stages/survive.py aggregate).
    evaluated = [dict(index='0', sha=anchor_sha(exp)),
                 *(r for r in commits if int(r['index']) not in skipped and read_json(exp/f'results/builds/{r["index"]}.json')['build'] == 'ok')]

    shas = {int(r['index']): r['sha'] for r in evaluated}
    keys = {}

    def key(index, group):
        if (index, group) not in keys:
            keys[index, group] = measurement_key(adapter, shas[index], group, frozen[group])
        return keys[index, group]

    def current(index, group):
        """A saved row is reused only for the same commit, tests and inputs."""
        raw = read_json(exp/f'results/raw/{index}-{group}.json')
        return (raw is not None and raw.get('execution') == 'batch' and raw.get('sha') == shas[index]
                and raw.get('key') == key(index, group) and [m['id'] for m in raw['methods']] == [t['id'] for t in frozen[group]])

    def prepare(row, pending):
        index = int(row['index'])
        return None, (True if all(current(index, g) for g in groups) else None)

    def job(row, context):
        index = int(row['index'])
        # Put back first: the production files are listed from the checkout, and a run that was
        # stopped can have left one of them removed. What is put back goes into the first row.
        left = adapter.restore_tree(index)
        production = adapter.production_files(adapter.root(index))
        for group in groups:
            if current(index, group):
                continue
            methods, run = run_group(adapter, index, group, frozen[group], 'survive', production=production, restored=left,
                                     test_timeout=config['survival']['test_timeout'])
            left = []
            # Test files that changed the package: what they changed was put back before the next file ran.
            restored = {'restored': run['restored']} if run['restored'] else {}
            # The lines that ran outside every test, with the test files of the processes they ran in (cover reads them).
            write_json(exp/f'results/raw/{index}-{group}.json', dict(index=index, sha=row['sha'], group=group, phase='A',
                                                                    execution='batch', status='evaluated', key=key(index, group),
                                                                    methods=methods, outside=list(run['outside'].values()),
                                                                    **restored), compress=True)
            for entry in run['restored']:
                log(exp, f'survive: {index} {group}: {entry["file"] or "an earlier run"} changed {len(entry["paths"])} '
                         f'paths of the checkout ({", ".join(entry["paths"][:3])}); put back', config)
        return True

    def completed(row, result):
        log(exp, f'survive: {row["index"]} recorded', config)

    dispatch(evaluated, config['runner']['workers']['survive'], prepare, job, completed)
    curves = aggregate(exp, config)
    runtime_titles.record(exp, config)
    return 'Passing at the last index: '+', '.join(f'{g}={curves[-1][g+"_alive"]}' for g in groups)
