"""The frozen population, and the part of it that passes at t.

Generation ends at t. Every counted generated test and every developer test
the build ran at t is frozen, and survive runs each of them at t (index 0):
that run is the outcome of generation, reported per group in tests-at-t.

A group from t on is its frozen methods that pass at t. They are the
denominator of survival and the methods whose executed lines are the group's
coverage. A method that does not pass at t is not followed: it is in no
survival count and no coverage, also when it passes at a later commit.
"""
import hashlib
import json

from .io import read_json

PASSING_AT_T = 'results/passing-at-t.json'
CONSISTENCY = 'results/survival-consistency.json'


def frozen_population(exp, config=None, default=None):
    """Each group's frozen methods, fixed at the end of generate. Survive runs
    every one of them at t and at every evaluated commit."""
    return read_json(exp/'results/frozen-denominators.json', default)


def population_digest(frozen):
    """Identity of a frozen population. Survive's aggregation saves it beside its
    counts, which are of that population and of no other."""
    return hashlib.sha256(json.dumps(frozen, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def passing_at_t(exp, config=None, default=None):
    """Each group's frozen methods that pass at t, in frozen order.

    Survive's aggregation fixes them (PASSING_AT_T) for the population it ran.
    `default` is returned while they are not fixed for the current population
    (generate fixed another one since), and for results aggregated before this
    rule, whose tables count every frozen method.
    """
    ids = read_json(exp/PASSING_AT_T)
    frozen = frozen_population(exp, config)
    if ids is None or frozen is None:
        return default
    # Results without the digest were written by hand or copied without it.
    aggregated = (read_json(exp/CONSISTENCY) or {}).get('frozen_sha256')
    if aggregated is not None and aggregated != population_digest(frozen):
        return default
    return {g: [t for t in rows if t['id'] in members] for g, rows in frozen.items()
            for members in [set(ids.get(g, ()))]}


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
    at t, or the whole frozen population for results aggregated before that rule.

    They are the counts survive last aggregated, like the curve beside them:
    after generate has fixed another population and before survive has run it,
    they are still of the population before, and so is the curve.
    """
    ids = read_json(exp/PASSING_AT_T)
    if ids is None:
        return frozen_counts(exp, config)
    followed = passing_at_t(exp, config)
    if followed is not None:
        return {g: len(rows) for g, rows in followed.items()}
    return {g: len(members) for g, members in ids.items()}
