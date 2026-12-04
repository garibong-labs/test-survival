"""Pure composition and aggregation rules, independent of Java execution."""
from collections import Counter, defaultdict
import random

from ..config import canonical_hash
from ..rules.survival import transition


def identity(test):
    return test['class']+'#'+test['method']


def execution_id(test):
    return test.get('execution_hash', test['file_hash'])


def key(test):
    return execution_id(test)+'|'+identity(test)


def segment(number, index, carried, new):
    members = [dict(t, composition='carried') for t in carried] + [dict(t, composition='new') for t in new]
    if len({key(t) for t in members}) != len(members):
        raise ValueError('Duplicate test in segment')
    return dict(segment=number, start=index, segment_denominator=len(members), carried=[key(t) for t in carried],
                new=[key(t) for t in new], tests=members)


def regenerate(current, passing, pool, *, action, developer, seed, index):
    """`passing` holds the members passing at the trigger index; fill replaces the others."""
    survivors = [t for t in current['tests'] if key(t) in passing]
    if action == 'reset':
        return segment(current['segment']+1, index, [], pool)
    if action != 'fill':
        raise ValueError('Unknown regeneration action')
    if developer:
        ids = {identity(t) for t in survivors}
        replacements = [t for t in pool if identity(t) not in ids]
    else:
        broken = Counter(t['unit'] for t in current['tests'] if key(t) not in passing)
        choices = defaultdict(list)
        surviving = {key(t) for t in survivors}
        for t in pool:
            if key(t) not in surviving:
                choices[t['unit']].append(t)
        replacements = []
        for unit, count in sorted(broken.items()):
            candidates = sorted(choices[unit], key=lambda t: (t['id'], key(t)))
            rng = random.Random(canonical_hash([seed, index, unit]))
            replacements.extend(rng.sample(candidates, min(count, len(candidates))))
    return segment(current['segment']+1, index, survivors, replacements)


def assemble(tests, runs):
    """Map shared physical method results onto the selected segment members."""
    result = []
    for t in tests:
        run = runs[execution_id(t)]
        matches = [r for r in run['methods'] if identity(r) == identity(t)]
        if len(matches) != 1:
            raise ValueError('Missing or ambiguous shared run method: '+key(t))
        result.append({**matches[0], 'id': key(t)})
    return result


def evaluate(current, passing, observations, evaluated=True):
    """Judge every segment member at an evaluated commit; carry counts otherwise."""
    wanted = {key(t) for t in current['tests']}
    if evaluated and {r['id'] for r in observations} != wanted:
        raise ValueError('Run methods differ from segment denominator')
    now, broken, recovered = transition(passing, observations, evaluated=evaluated)
    carried = set(current['carried'])
    return now, broken, recovered, dict(segment=current['segment'], segment_denominator=current['segment_denominator'],
                                         alive=len(now), broken=len(broken), recovered=len(recovered),
                                         carried_alive=len(now & carried), new_alive=len(now - carried))


def state_changes(index, sha, group, segment, broken, recovered):
    return [dict(index=index, sha=sha, group=group, segment=segment, id=t['id'], change=change, state=t['state'], flaky=t.get('flaky', False))
            for change, rows in (('broke', broken), ('recovered', recovered)) for t in rows]


STATE_CHANGES = ['index', 'sha', 'group', 'segment', 'id', 'change', 'state', 'flaky']
