"""Per-test line evidence shared by batch baselines and policy execution."""
from ..io import read_csv, read_json, result_exists
from .survival import NOT_RUN


def usable_lines(row):
    """A non-executing retry cannot supply coverage for a verdict that ran.

    A verdict that says the method did not run needs no line evidence: it holds
    no executed line, with or without a `lines` field (a batch JVM fallback
    records none), unless a retry did run the method. A retry that did not run
    it either confirms the verdict.
    """
    retry = row.get('remeasured_state')
    if row.get('state') in NOT_RUN and retry in (None, *NOT_RUN):
        return True
    return 'lines' in row and retry in (None, 'pass', 'fail')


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


def outside_lines(raw, rows):
    """(covered, passing): the lines of a survive row that ran outside every test.

    A JavaScript row lists under `outside` the production lines that ran while
    the test files and the package loaded and in hooks, with the test files of
    the process they ran in. Such lines are no test's lines. They count for the
    group when a test of one of those files ran to its end at the commit (`ran`
    of its method), and as covered by passing tests when one of them passed.
    A file that failed to load, or none of whose tests ran (a failing "before"
    hook, a loop that declared no test), adds nothing. rows are the units the
    lines are counted for (the group's methods passing at t), which name the
    file of each id: a test that is not one of them brings no line of its
    process. A Java row has no such lines.
    """
    covered, passing = set(), set()
    if not raw.get('outside'):
        return covered, passing
    file_of = {row['id']: row['file'] for row in rows}
    members = [m for m in raw['methods'] if m['id'] in file_of and m.get('ran') and m['state'] not in NOT_RUN]
    ran = {file_of[m['id']] for m in members}
    passed = {file_of[m['id']] for m in members if m['state'] == 'pass'}
    for process in raw['outside']:
        lines = {(file, int(line)) for file, line in process['lines']}
        if not ran.isdisjoint(process['files']):
            covered |= lines
        if not passed.isdisjoint(process['files']):
            passing |= lines
    return covered, passing


def projected_lines(row, universe):
    """Keep origin coordinates that still exist in the current executable universe."""
    lines = row.get('lines')
    if lines is None or universe is None:
        return lines
    return [line for line in lines if tuple(line) in universe]
