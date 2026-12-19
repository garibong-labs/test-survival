"""The frozen population: the screened generated tests and the developer tests."""
from .io import read_json


def frozen_population(exp, config=None, default=None):
    """Each group's frozen methods. Survive measures them at t as index 0;
    no method leaves the denominator after screen."""
    return read_json(exp/'results/frozen-denominators.json', default)


def denominator_counts(exp, config=None):
    frozen = frozen_population(exp, config)
    return ({g: len(rows) for g, rows in frozen.items()} if frozen is not None
            else read_json(exp/'results/denominators.json'))
