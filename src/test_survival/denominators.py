"""The frozen population: every counted generated test and every developer test the build ran at t."""
from .io import read_json


def frozen_population(exp, config=None, default=None):
    """Each group's frozen methods, fixed at the end of generate. Survive
    measures them at t as index 0; no method ever leaves the denominator."""
    return read_json(exp/'results/frozen-denominators.json', default)


def denominator_counts(exp, config=None):
    frozen = frozen_population(exp, config)
    return ({g: len(rows) for g, rows in frozen.items()} if frozen is not None
            else read_json(exp/'results/denominators.json'))
