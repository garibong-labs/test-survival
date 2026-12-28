"""The rounds of a group are those of one set of model.request fields.

A generator keeps what an earlier run saved, so a configuration with other fields
would be given rounds it did not generate. The generate stage stops before that,
for every group, in both languages.
"""
from types import SimpleNamespace

import pytest

from test_survival.config import stage_hash, validate
from test_survival.io import read_json, write_csv, write_json
from test_survival.model import request

FP8 = {'provider': {'quantizations': ['fp8']}}
BF16 = {'provider': {'quantizations': ['bf16']}}


def configuration(language, fields=None, names=('one', 'two')):
    data = {'name': 'bound', 'project': {'repo': '/p'}, 'anchor': 't',
            'generators': [{'name': name, 'method': 'ouedraogo', 'impl': 'native', 'rounds': {'max': 2}} for name in names]}
    if language == 'javascript':
        data['project'].update(language='javascript', build='auto')
        data['survival'] = {'execution': 'batch'}
    if fields is not None:
        data['model'] = {'request': fields}
    return validate(data)


def test_a_group_says_its_fields_before_its_first_round_and_keeps_no_round_of_others(tmp_path):
    plain, fp8, bf16 = (configuration('java', fields) for fields in (None, FP8, BF16))
    marker = tmp_path/'generated/one'/request.BOUND
    # Nothing generated: the group is bound to the fields of now, and to none without a file.
    request.bind(tmp_path, plain, 'one')
    assert not marker.exists() and not (tmp_path/'generated/one').exists()
    request.bind(tmp_path, fp8, 'one')
    assert read_json(marker) == FP8
    request.bind(tmp_path, bf16, 'one')
    assert read_json(marker) == BF16
    # A run that stopped before its first round leaves no fields behind for a configuration without any.
    request.bind(tmp_path, plain, 'one')
    assert not marker.exists()
    request.bind(tmp_path, fp8, 'one')
    # Once a round is begun, finished or not, the group is that of its fields.
    (tmp_path/'generated/one/round1').mkdir()
    request.bind(tmp_path, fp8, 'one')
    request.check_groups(tmp_path, fp8)
    for other in (plain, bf16, configuration('java', {})):
        with pytest.raises(RuntimeError, match=r'saved rounds of one were generated with other model.request fields.*'
                                                  r'--group one --force') as stopped:
            request.bind(tmp_path, other, 'one')
        assert 'fp8' not in str(stopped.value) and 'bf16' not in str(stopped.value)
        with pytest.raises(RuntimeError, match='--group one --force'):
            request.check_groups(tmp_path, other)
        # Not for the group a run generates again from nothing.
        request.check_groups(tmp_path, other, forced=['one'])
    assert read_json(marker) == FP8
    # Rounds saved before there was the setting, or by an import, say nothing: they were generated with none.
    (tmp_path/'generated/two/round1').mkdir(parents=True)
    request.bind(tmp_path, plain, 'two')
    request.bind(tmp_path, configuration('java', {}), 'two')
    assert not (tmp_path/'generated/two'/request.BOUND).exists()
    with pytest.raises(RuntimeError, match=r'saved rounds of two .*--group two --force'):
        request.check_groups(tmp_path, fp8)
    # Several groups: one group generated again would stop at the next.
    with pytest.raises(RuntimeError, match=r'saved rounds of one, two .*--force and without --group') as stopped:
        request.check_groups(tmp_path, bf16)
    assert '--group one' not in str(stopped.value) and '--group two' not in str(stopped.value)
    # Also for the run that generates one of them again: it stops for the other and has then generated nothing,
    # so the rerun of the other alone would stop in turn, each error naming the other group.
    for forced in (['one'], ['two']):
        with pytest.raises(RuntimeError, match=r'saved rounds of one, two .*--force and without --group') as stopped:
            request.check_groups(tmp_path, bf16, forced=forced)
        assert '--group one' not in str(stopped.value) and '--group two' not in str(stopped.value)
    request.check_groups(tmp_path, bf16, forced=['one', 'two'])
    # The other group is of these fields: only one is named, also to a run that generates the other again.
    for forced in ([], ['two']):
        with pytest.raises(RuntimeError, match='--group one --force'):
            request.check_groups(tmp_path, plain, forced=forced)
    request.check_groups(tmp_path, plain, forced=['one'])


@pytest.fixture(params=['java', 'javascript'])
def stage(request, tmp_path, monkeypatch):
    """The generate stage of a language with a generator that makes a round and counts what it was asked for."""
    language, made = request.param, []

    class Fake:
        def __init__(self, exp, config, group=None):
            self.exp, self.config, self.group = exp, config, group

        def setup_runner(self):
            pass

        def generate(self, round_no):
            directory = self.exp/'generated'/self.group['name']/f'round{round_no}'
            # What was already asked is kept, as the generators keep a round, a record or a call.
            if not (directory/'asked.json').exists():
                if (self.group['name'], round_no) in rounds.stop:
                    directory.mkdir(parents=True, exist_ok=True)
                    raise KeyboardInterrupt
                made.append((self.group['name'], round_no))
                write_json(directory/'asked.json', self.config['model']['request'])
            return SimpleNamespace(files=[], calls=[])

    if language == 'java':
        from test_survival.adapters import java_maven
        from test_survival.stages import generate
        monkeypatch.setattr(java_maven, 'JavaMavenAdapter', Fake)
        monkeypatch.setattr(generate, 'OuedraogoNative', Fake)
    else:
        from test_survival.js.stages import generate
        monkeypatch.setitem(generate.IMPLEMENTATIONS, 'ouedraogo', Fake)
    monkeypatch.setattr(generate, 'verify_tools', lambda *a: None)
    monkeypatch.setattr(generate, 'count_round', lambda exp, config, g, directory, kept, **how: (kept, dict(files=0, files_with_tests=1)))
    monkeypatch.setattr(generate, 'freeze', lambda exp, config: 'populations fixed')
    # The first round of a group ends its generation unless a test says a round is to follow.
    rounds = SimpleNamespace(next=set(), stop=set())
    monkeypatch.setattr(generate, 'decision', lambda limits, round_no, *a: 'next' if round_no in rounds.next else 'max-rounds')
    write_csv(tmp_path/'dev/dev-denominator.csv', [], ['id'])

    def run(fields=None, **how):
        return generate.run(tmp_path, configuration(language, fields), **how)

    def completed(fields=None):
        config = configuration(language, fields)
        write_json(tmp_path/'state/generate.json', dict(
            status='completed', config_hash=stage_hash(config, 'generate'),
            group_hashes={g['name']: stage_hash(config, 'generate', g['name']) for g in config['generators']}))

    return SimpleNamespace(language=language, exp=tmp_path, run=run, made=made, rounds=rounds, completed=completed,
                           hashes=lambda: {name: read_json(tmp_path/'generated'/name/'rounds.json')['config_hash'] for name in ('one', 'two')},
                           asked=lambda name, round_no=1: read_json(tmp_path/'generated'/name/f'round{round_no}/asked.json'))


@pytest.mark.parametrize('before, after', [(None, FP8), (FP8, BF16), (FP8, None), (FP8, {})],
                         ids=['added', 'changed', 'removed', 'emptied'])
def test_generate_keeps_no_round_of_other_request_fields(stage, before, after):
    assert 'populations fixed' in stage.run(before)
    stage.completed(before)
    made, hashes = list(stage.made), stage.hashes()
    assert made == [('one', 1), ('two', 1)]
    assert (read_json(stage.exp/'generated/one'/request.BOUND) if before else None) == before
    # The same configuration keeps its rounds.
    assert stage.run(before).startswith('one: already generated; two: already generated')
    # Other fields: nothing is asked, kept or given the hash of the new configuration, with or without a group named.
    for how in ({}, dict(group='one'), dict(group='two')):
        with pytest.raises(RuntimeError, match=r'saved rounds of one, two were generated with other model.request fields.*'
                                                  r'--force and without --group'):
            stage.run(after, **how)
    # One group generated again from nothing would leave the other with the hash of fields it was not generated with.
    # The run stops before it generates, so both groups are still of the old fields and the rerun named is the one
    # for all groups: the rerun of the other group alone would stop the same way.
    for name in ('one', 'two'):
        with pytest.raises(RuntimeError, match=r'saved rounds of one, two .*--force and without --group') as stopped:
            stage.run(after, group=name, force=True)
        assert '--group one' not in str(stopped.value) and '--group two' not in str(stopped.value)
    assert stage.made == made and stage.hashes() == hashes
    assert stage.asked('one') == stage.asked('two') == (before or {})
    # Every group generated again is generated with the new fields, and says so.
    assert 'populations fixed' in stage.run(after, force=True)
    assert stage.made == made+[('one', 1), ('two', 1)]
    assert stage.asked('one') == stage.asked('two') == (after or {})
    for name in ('one', 'two'):
        assert (read_json(stage.exp/'generated'/name/request.BOUND) if after else None) == (after or None)
    assert stage.hashes() != hashes
    stage.completed(after)
    assert stage.run(after).startswith('one: already generated; two: already generated')
    # Putting the fields back does not make the new rounds those of the old fields.
    with pytest.raises(RuntimeError, match='other model.request fields'):
        stage.run(before)


def test_generate_adds_no_round_of_other_request_fields_to_an_interrupted_group(stage):
    # Group one is to have two rounds and the run stops in its second; group two was not begun.
    stage.rounds.next, stage.rounds.stop = {1}, {('one', 2)}
    with pytest.raises(KeyboardInterrupt):
        stage.run(FP8)
    assert stage.made == [('one', 1)] and stage.asked('one') == FP8
    assert not (stage.exp/'generated/two').exists()
    stage.rounds.stop = set()
    # Going on with other fields would make a group of two rounds with two sets of fields, and
    # group two, which is asked for nothing yet, is not begun beside it either.
    for fields in (BF16, None):
        for how in ({}, dict(group='one'), dict(group='two')):
            with pytest.raises(RuntimeError, match=r'saved rounds of one were generated with other model.request fields.*'
                                                      r'--group one --force'):
                stage.run(fields, **how)
    assert stage.made == [('one', 1)] and not (stage.exp/'generated/two').exists()
    # With its own fields the group goes on where it stopped.
    assert 'populations fixed' in stage.run(FP8)
    assert stage.made == [('one', 1), ('one', 2), ('two', 1), ('two', 2)]
    assert all(stage.asked(name, round_no) == FP8 for name in ('one', 'two') for round_no in (1, 2))


def test_the_rerun_an_error_names_is_one_that_works(stage):
    # Only group one was generated, with fp8. Under bf16 neither group is generated beside it, and the error names
    # the one group to generate again; that rerun works, and the other group follows.
    assert 'not yet: two' in stage.run(FP8, group='one') or stage.language == 'java'
    for how in ({}, dict(group='two'), dict(group='two', force=True)):
        with pytest.raises(RuntimeError, match=r'saved rounds of one were generated with other model.request fields.*'
                                                  r'--group one --force'):
            stage.run(BF16, **how)
    assert stage.made == [('one', 1)]
    stage.run(BF16, group='one', force=True)
    assert 'populations fixed' in stage.run(BF16)
    assert stage.made == [('one', 1), ('one', 1), ('two', 1)] and stage.asked('one') == stage.asked('two') == BF16
    # Both groups are of bf16 now. Under fp8 each rerun of one group names the rerun of all, and that one works.
    stage.completed(BF16)
    for how in ({}, dict(group='one', force=True), dict(group='two', force=True)):
        with pytest.raises(RuntimeError, match=r'--force and without --group'):
            stage.run(FP8, **how)
    assert len(stage.made) == 3
    assert 'populations fixed' in stage.run(FP8, force=True)
    assert stage.made[3:] == [('one', 1), ('two', 1)] and stage.asked('one') == stage.asked('two') == FP8
