"""Per-commit verdicts with a fixed method denominator.

Every method of a group is judged at every evaluated commit. A method that
does not pass stays in the denominator and is judged again at the next one.
"""

import os

FAILURES={'compile-fail','fail','error','timeout','absent'}
# Summaries of the removed cumulative rule that a rerun no longer writes.
SUPERSEDED=('first-failures.csv','alive-entering.json','alive.json')
RETIRED='cumulative-rule'


def retire_cumulative(folder):
    """Move the summaries of the removed cumulative rule out of the active results.

    Called after the per-commit summaries of the folder are published. The old
    files are kept, in a folder that names the rule they belong to.
    """
    for name in SUPERSEDED:
        for old in (folder/name,folder/(name+'.gz')):
            if old.is_file():
                (folder/RETIRED).mkdir(exist_ok=True)
                os.replace(old,folder/RETIRED/old.name)
# Compile failures and absent methods did not run: they hold no executed lines.
NOT_RUN={'compile-fail','absent'}


def transition(passing, methods, *, evaluated=True):
    """Return the passing ids at this commit and the rows that broke or recovered."""
    if not evaluated:
        return set(passing),[],[]
    now=set();broken=[];recovered=[]
    for row in methods:
        if row['state']=='pass':
            now.add(row['id'])
            if row['id'] not in passing:recovered.append(dict(row))
        elif row['state'] in FAILURES:
            if row['id'] in passing:broken.append(dict(row))
        else:
            raise ValueError('Unknown method state: '+row['state'])
    return now,broken,recovered


def outcome(broken_commits, last_state):
    if not broken_commits:return 'always-pass'
    return 'recovered' if last_state=='pass' else 'broken-at-end'
