"""Per-test line evidence shared by batch baselines and policy execution."""
from ..io import read_csv, read_json, result_exists
from .survival import NOT_RUN


def usable_lines(row):
    """A non-executing retry cannot supply coverage for a verdict that ran.

    When the preserved verdict itself says the method did not run, a retry that
    did not run it either confirms that it holds no executed line.
    """
    if 'lines' not in row:
        return False
    retry = row.get('remeasured_state')
    return retry in (None, 'pass', 'fail') or (row.get('state') in NOT_RUN and retry in NOT_RUN)


def coordinates(exp, index, groups):
    """The denominator survives a failed per-test coverage JVM."""
    for g in groups:
        path = exp/f'results/coverage/{index}-{g}-lines.csv'
        if result_exists(path):
            return {(row['file'], int(row['line'])) for row in read_csv(path)}
    for g in groups:
        raw = read_json(exp/f'results/raw-coverage/{index}-{g}.json', {})
        if 'universe' in raw:
            return {tuple(line) for line in raw['universe']}
    raise ValueError(f'Missing production line universe at measured index {index}')


def projected_lines(row, universe):
    """Keep origin coordinates that still exist in the current executable universe."""
    lines = row.get('lines')
    if lines is None or universe is None:
        return lines
    return [line for line in lines if tuple(line) in universe]
