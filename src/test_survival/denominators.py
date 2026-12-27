"""The frozen population, and the part of it that passes at t.

Generation ends at t. Every counted generated test and every developer test
the build ran at t is frozen, and survive runs each of them at t (index 0):
that run is the outcome of generation, reported per group in tests-at-t.

A group from t on is its frozen methods that pass at t. They are the
denominator of survival and the methods whose executed lines are the group's
coverage. A method that does not pass at t is not followed: it is in no
survival count and no coverage, also when it passes at a later commit.
"""
import json

from .io import read_json, write_json

PASSING_AT_T = 'results/passing-at-t.json'


def frozen_population(exp, config=None, default=None):
    """Each group's frozen methods, fixed at the end of generate. Survive runs
    every one of them at t and at every evaluated commit."""
    return read_json(exp/'results/frozen-denominators.json', default)


def passing_at_t(exp, config=None, default=None):
    """Each group's frozen methods that pass at t, in frozen order.

    Survive's aggregation fixes them (PASSING_AT_T). `default` is returned
    while they are not fixed, and for results aggregated before this rule,
    whose tables count every frozen method.
    """
    ids = read_json(exp/PASSING_AT_T)
    frozen = frozen_population(exp, config)
    if ids is None or frozen is None:
        return default
    return {g: [t for t in rows if t['id'] in members] for g, rows in frozen.items()
            for members in [set(ids.get(g, ()))]}


def fix_frozen(exp, frozen):
    """Write the frozen population, fixed at the end of generate.

    The methods passing at t belong to the population survive ran. When that
    population changes they are removed with it: until survive has run the
    new one, readers see its frozen counts and no denominator of another
    population.
    """
    if json.loads(json.dumps(frozen)) != frozen_population(exp):
        (exp/PASSING_AT_T).unlink(missing_ok=True)
    write_json(exp/'results/frozen-denominators.json', frozen)


def followed_population(exp, config=None):
    """passing_at_t for the stages after survive, which cannot run without it."""
    population = passing_at_t(exp, config)
    if population is None:
        raise RuntimeError('The methods passing at t are not fixed yet; run the survive stage first')
    return population


def frozen_counts(exp, config=None):
    frozen = frozen_population(exp, config)
    return ({g: len(rows) for g, rows in frozen.items()} if frozen is not None
            else read_json(exp/'results/denominators.json'))


def denominator_counts(exp, config=None):
    """The denominators the saved survival counts are over: the methods passing
    at t, or the whole frozen population for results aggregated before that rule."""
    followed = passing_at_t(exp, config)
    if followed is not None:
        return {g: len(rows) for g, rows in followed.items()}
    # Saved results that no longer hold the frozen population.
    ids = read_json(exp/PASSING_AT_T)
    if ids is not None:
        return {g: len(members) for g, members in ids.items()}
    return frozen_counts(exp, config)
