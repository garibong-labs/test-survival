"""Fields an experiment adds to the body of every model request.

`model.request` in the experiment configuration is a mapping of request-body
fields, for example the provider routing or the reasoning effort of the API. Every
generator sends them with each request: the native client, the KTester author tool
and testpilot2. The fields a generator sets itself (`MODEL_REQUEST_RESERVED` in
config.py) cannot be given there. Without the setting a request is what it always was.

The rounds of a group are those of one set of fields. A generator keeps what a run
before it saved (a round, a target's record, a call), and not every one of those says
what was sent for it, so a group says it once, in `generated/<group>/model-request.json`,
before its first round is begun. The generate stage looks at that of every group before
it generates or keeps anything: rounds of other fields are not kept, added to or given
the hash of this configuration. An import brings a group's rounds with what they say
(importer.py): only rounds of this configuration's fields are imported.
"""
import json
from pathlib import Path

from ..io import read_json, write_json

# In generated/<group>: the fields the group's rounds were generated with. A group
# generated with none has no such file, as one generated before there was the setting.
BOUND = 'model-request.json'


def request_options(model):
    """The configured fields as plain JSON values; empty when none are configured."""
    return json.loads(json.dumps(model.get('request') or {}))


def begun(exp, group):
    """Whether a group has a round, finished or not."""
    return any(path.is_dir() for path in (Path(exp)/'generated'/group).glob('round*'))


def bound(exp, group):
    """The fields the rounds of a group were generated with; none where it does not say any."""
    recorded = read_json(Path(exp)/'generated'/group/BOUND)
    return recorded if isinstance(recorded, dict) else {}


def other_fields(exp, config, group):
    """Whether a group has rounds that were generated with other fields than the configuration has now."""
    return begun(exp, group) and bound(exp, group) != request_options(config['model'])


def check_groups(exp, config, forced=()):
    """Stop instead of keeping the rounds of a group that were generated with other request fields.

    For every group of the experiment, before a run generates or keeps anything: a group this
    run adds nothing to would otherwise be given the hash of a configuration it was not generated
    with, and a group before it in the configuration would be asked for first. `forced` names
    the groups this run generates again from nothing, which have no round to keep: the run stops
    for the others only. The rerun the error names is chosen from all of them, though: a run
    that stops has generated nothing again, so with two such groups the rerun of either one
    would stop at the other, each naming the other. The values are not repeated here: the
    configuration has those of now, the group's file those of then.
    """
    other = [g['name'] for g in config['generators'] if other_fields(exp, config, g['name'])]
    if not set(other)-set(forced):
        return
    if len(other) == 1:
        again = f'rerun generate with --group {other[0]} --force to generate that group again'
    else:
        again = ('--group takes one group, so rerun generate with --force and without --group, which generates every '
                 'group of the experiment again')
    raise RuntimeError(
        f'The saved rounds of {", ".join(other)} were generated with other model.request fields than the configuration '
        f'has now (generated/<group>/{BOUND} says which; without that file, none), and a round is not kept, added to '
        f'or counted as one of this configuration; {again}, or put model.request back')


def bind(exp, config, group):
    """Say which fields a group is generated with, before its first round; stop where its rounds are of other fields."""
    check_groups(exp, dict(config, generators=[g for g in config['generators'] if g['name'] == group]))
    if begun(exp, group):
        return
    path, fields = Path(exp)/'generated'/group/BOUND, request_options(config['model'])
    if fields:
        write_json(path, fields)
    elif path.exists():
        # Left by a run that stopped before its first round.
        path.unlink()
