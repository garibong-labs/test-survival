import json
from pathlib import Path
import yaml

from test_survival.config import load,stage_hash
from test_survival.importer import import_experiment
from test_survival.io import read_json


def test_legacy_retry_and_round_manifest_synthesis(tmp_path):
    src=tmp_path/'reference';exp=tmp_path/'replay';exp.mkdir()
    config={'name':'test','project':{'repo':'/project'},'anchor':'v1','generators':[{'name':'o','method':'ouedraogo','impl':'native','rounds':{'max':2}}]}
    (exp/'experiment.yaml').write_text(yaml.safe_dump(config))
    for name in ['round2','round1-retry','round1']:
        p=src/'generated/o'/name;p.mkdir(parents=True)
        (p/'funnel.json').write_text('{"compiled":0}')
        (p/'source.java').write_text('source')
    import_experiment(exp,src,'generated')
    manifest=read_json(exp/'generated/o/rounds.json')
    assert manifest['source']=='imported'
    assert [r['directory'] for r in manifest['rounds']]==['round1','round1-retry','round2']
    assert [r['round'] for r in manifest['rounds']]==[1,2,3]
    assert [r['archived_retry'] for r in manifest['rounds']]==[0,1,0]
    assert not (src/'generated/o/rounds.json').exists()
    state=read_json(exp/'state/generate.json')
    assert state['config_hash']==stage_hash(load(exp),'generate')
    # The next run of generate counts the imported rounds without generating again.
    assert state['status']=='pending'
    assert len(read_json(exp/'state/import.json')['generated']['files'])==6


def test_import_checks_ktester_post_process_before_copying(tmp_path):
    import pytest
    from test_survival.io import write_json
    from test_survival.pipeline import PipelineError
    src, dest = tmp_path/'source', tmp_path/'destination'
    dest.mkdir()
    (dest/'experiment.yaml').write_text(yaml.safe_dump(dict(name='fixture', project=dict(repo='/project'),
        anchor='v1', generators=[dict(name='k', method='ktester', tool_path='/unused')])))
    archive = src/'generated/k/round1'
    write_json(archive/'run.json', dict(status='completed'))
    write_json(archive/'funnel.json', dict(compiled=0))
    with pytest.raises(PipelineError, match='unverified KTester'):
        import_experiment(dest, src, 'generated')
    assert not (dest/'generated').exists()


def test_import_brings_only_rounds_of_this_configurations_request_fields(tmp_path):
    # The imported rounds get the hash of the destination's configuration, so they must be rounds of its
    # model.request fields, and they are not laid over rounds of other fields: the group's file would then
    # say of the new files what it said of the old ones.
    import pytest
    from test_survival.io import write_json
    from test_survival.model.request import BOUND
    from test_survival.pipeline import PipelineError
    fp8, bf16 = ({'provider': {'quantizations': [value]}} for value in ('fp8', 'bf16'))

    def archive(name, fields, groups=('alpha', 'beta')):
        for group in groups:
            directory = tmp_path/name/'generated'/group/'round1'
            write_json(directory/'funnel.json', dict(compiled=0))
            (directory/'Test.java').write_text(f'// {name}')
            if fields:
                write_json(directory.parent/BOUND, fields)
        return tmp_path/name

    def destination(name, fields=None):
        exp = tmp_path/name
        exp.mkdir(exist_ok=True)
        (exp/'experiment.yaml').write_text(yaml.safe_dump(dict(
            name='fixture', project=dict(repo='/project'), anchor='v1', **(dict(model=dict(request=fields)) if fields is not None else {}),
            generators=[dict(name=group, method='ouedraogo', impl='native') for group in ('alpha', 'beta')])))
        return exp

    def files(exp):
        return {path.relative_to(exp).as_posix(): path.read_bytes() for path in sorted(exp.rglob('*')) if path.is_file()}

    plain, pinned, other = archive('plain', None), archive('pinned', fp8), archive('other', bf16)
    # A clean destination takes the rounds of its own fields, and none of others; nothing is copied before every group is looked at.
    for exp, good, bad in ((destination('to-plain'), plain, (pinned, other)), (destination('to-empty', {}), plain, (pinned, other)),
                           (destination('to-pinned', fp8), pinned, (plain, other))):
        for source in bad:
            with pytest.raises(PipelineError, match=r'Cannot import generated/alpha: .*other model.request fields.*Nothing was imported'):
                import_experiment(exp, source, 'generated')
            assert not (exp/'generated').exists() and not (exp/'state/import.json').exists() and not (exp/'state/generate.json').exists()
        import_experiment(exp, good, 'generated')
        assert (exp/'generated/beta/round1/Test.java').read_text() == f'// {good.name}'
        assert (read_json(exp/'generated/alpha'/BOUND) if good is pinned else None) == (fp8 if good is pinned else None)
        # The same import again, and another archive of the same fields, are taken.
        import_experiment(exp, good, 'generated')
        again = archive(f'{good.name}-again', fp8 if good is pinned else None)
        import_experiment(exp, again, 'generated')
        assert (exp/'generated/alpha/round1/Test.java').read_text() == f'// {again.name}'
        # After an import of this configuration's fields, an archive of others is still not taken: the file of
        # the earlier import says nothing about the files of this one.
        was = files(exp)
        for source in bad:
            with pytest.raises(PipelineError, match='Cannot import generated/alpha'):
                import_experiment(exp, source, 'generated')
        assert files(exp) == was
    # One group of other fields stops the import of all, before the first is copied.
    mixed = archive('mixed', fp8, groups=('alpha',))
    archive('mixed', None, groups=('beta',))
    exp = destination('to-mixed', fp8)
    with pytest.raises(PipelineError, match='Cannot import generated/beta'):
        import_experiment(exp, mixed, 'generated')
    assert not (exp/'generated').exists()
    # The destination has rounds of other fields than it configures now: an archive of the configured fields is not laid over them.
    exp = destination('changed')
    import_experiment(exp, plain, 'generated')
    destination('changed', fp8)
    was = files(exp)
    with pytest.raises(PipelineError, match=r'Cannot import generated/alpha over the rounds this experiment has.*Move .*generated/alpha away'):
        import_experiment(exp, pinned, 'generated')
    assert {path: data for path, data in files(exp).items() if path != 'experiment.yaml'} == \
        {path: data for path, data in was.items() if path != 'experiment.yaml'}
    # What a run that stopped before its first round left says nothing of imported rounds.
    exp = destination('stopped')
    write_json(exp/'generated/alpha'/BOUND, fp8)
    import_experiment(exp, plain, 'generated')
    assert not (exp/'generated/alpha'/BOUND).exists()
