from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from test_survival.config import ConfigError, STAGES, SCHEMA, Field, as_written, legacy_stage_hash, load, stage_hash, validate


ORIGINAL_HASHES = {
    'prepare': '411a76334ae02c686e52600ecd8856da787d3a9e8ca2ef13fe9755ed7570b939',
    'scope': '644ba28297719d17cb21e438806ccea505b834b3b2a0285b927cc1a10aa4d640',
    'generate': 'a0ad3d15b7e31d47348d11449b859883ecb129ee7b3b7ebb808629d7be5a778c',
    'screen': '81152d744fb0b89be839c07923ccaa3e0b4750e1145fc04f104c85bc7d4e7a36',
    'survive': '8b451906bcc6734934b8c5d70fe1742b0f4f43a304542d8a91a6419cef06e546',
    'cover': '04e019cf3b5032c21443663bdae54c18985c0b44f4820d79743dcfc49d511bd1',
    'report': '0a49ef7bedc08205f5aafc78463d75b31f3a850a9cb42bfecad881c6559b76f3',
}

EXAMPLE_HASHES = {
    'prepare': '1fa9dcdad95d323aa66e31cdc4c1b41fa1886dec4d54be3e306ddf006e16e89d',
    # Counting the generated tests at the end of generate (the screen stage
    # removed) changed everything after prepare. The group fingerprints that
    # decide whether a generator runs again are unchanged (test_testpilot).
    'scope': '3fbc5614059492ccc9fe587eb6efc78c5ad2b4860004dd5ebef82eb63c0c7536',
    'generate': '9981a5eb7d895e0a676bf36d629ccb8633468139e5c87052daec8227c2c20f30',
    # Following only the methods that pass at t changed the last three.
    'survive': 'd9ee97fd38712ed5b8a7db9216fee225e8f79144b7dc76d2bbc85b1f6fdd0d5a',
    'cover': '500c7a450f494ec3360d159fb1baae81d2d2b66de2f84817dbc3a0f9fc475eed',
    'report': '60ed700c7e756502f62fc3bbb7b42af87cf6255f0362969834a20fe6a2b51bf3',
}
# What the tool computed while a method failing at t stayed in the denominator
# and in the coverage of its group (6987a5d).
WHOLE_FROZEN_HASHES = {
    'survive': '51c8398835da41b5212f3621836632f38705447e155dfac6b761bf453f87825d',
    'cover': 'e55846e391e1660213c16834dc1940b26f46f8a0c593494ec48029805bfeae73',
    'report': '3607a6bbbeeff2f9b3b3eb21464dfa38ebc64661cf737f581e8245b0633a9a11',
}
# What the tool computed while screen was a stage of its own (90066f8).
SCREEN_STAGE_HASHES = {
    'scope': 'f084348b8bbabf9c2ace514d6e8d1b926fb133d156f0d91f82741fe29bdb92c1',
    'generate': 'fad542efedad766baad8bb3589c8fc44c55182f0eb8a09f00b793e71d34c1c14',
    'screen': '1b75e4db351c9c21b959d01f6523fa9e7eba53292ce0e5534ec56493759fea06',
    'survive': '4d142dd86249d5951db9df121dabf623d6a5830e5276b357811565f3e6842c09',
    'cover': '77e4db1ac92f74f718480983b7a175ecd6a15d51adc32316072cf91882ee1ac5',
    'report': '0e95314f0c910455b6a79e317605759ef9273c0dd00ad113b3ea88b8afd6e0d1',
}
# What the tool computed while control was a stage of its own (4cc0b43).
CONTROL_STAGE_HASHES = {
    'survive': '132a71c4d21dafda70252cece7b50c0e9a1f4e8e26e802c99407ca593210d5de',
    'cover': 'cab0167266400fa718bb4414d4e9dc0d1e006c6d85b11da7acdf41f378f2f392',
    'report': '8b5bd830b45a51faeab603aebe3729cd311279a0bdacce354bc997b08b10a9d2',
}
CUMULATIVE_RULE_HASHES = {
    'survive': '4e638c6b7d34e886421daf5acb426270c7ef7f8c55caadf74c6ec044c84d8ca4',
    'cover': 'c75bc05c37d9c70b2ea8d017369c057cccadef4d4ef4dfc809fe9515058557a8',
    'report': 'f38a752f10a4f15d8335306f6ce3b78017d4318efc3b341f7c6ea6c42c7fa0db',
}


@pytest.fixture
def minimal():
    return {'name': 'sample', 'project': {'repo': '/project'}, 'anchor': 'v1'}


def test_defaults_and_acceptance_example(minimal):
    c = validate(minimal)
    assert c['dev']['groups']==[{'name':'dev','display':'Dev','denominator':'project','derive_from':None,'frozen':True}]
    assert c['dev']['stable_runs']==1
    assert c['dev']['unmapped']=='error'
    assert c['runner']['workers'] == {'build': 4, 'survive': 4, 'cover': 4}
    assert c['scope']['rank_by'] == 'change-count'
    assert len(load(Path(__file__).parents[1] / 'examples/jsv-run2/experiment.yaml')['generators']) == 4
    assert minimal == {'name': 'sample', 'project': {'repo': '/project'}, 'anchor': 'v1'}


@pytest.mark.parametrize('patch, key', [
    ({'unexpected': 3}, 'unexpected'),
    ({'dev': {'unmapped': 'ignore'}}, 'dev.unmapped'),
    ({'runner': {'workers': {'survive': False}}}, 'runner.workers.survive'),
    ({'scope': {'target_methods': [80, 50]}}, 'scope.target_methods'),
    ({'scope': {'rule': 'explicit'}}, 'scope.classes'),
    ({'scope': {'rank_by': 'random'}}, 'scope.rank_by'),
    ({'population': {'matching': 'random'}}, 'population.matching'),
    ({'screen': {'matching': 'none'}}, 'screen was removed with the screen stage'),
    ({'screen': {}}, 'screen.stable_runs has no replacement'),
    ({'project': {'repo': '/p', 'language': 'javascript', 'build': 'maven'}}, 'project.language/project.build'),
    ({'project': {'repo': '/p', 'language': 'java', 'build': 'npm'}}, 'project.language/project.build'),
    ({'project': {'repo': '/p', 'language': 'javascript', 'build': 'auto'}}, 'survival.execution'),
    ({'project': {'repo': '/p', 'language': 'javascript', 'build': 'auto'}, 'survival': {'execution': 'batch'},
      'generators': [{'name': 'k', 'tool_path': '/k'}]}, 'not implemented for javascript'),
    ({'project': {'repo': '/p', 'module': '../escape'}}, 'project.module'),
    ({'generators': [{'name': 'dev', 'tool_path': '/k'}]}, 'name'),
    ({'generators': [{'name': 'k', 'tool_path': '/k', 'params': {'key': 'secret'}}]}, 'params.key'),
    ({'generators': [{'name': 'o', 'method': 'ouedraogo', 'impl': 'native', 'params': {'prompts': ['bogus']}}]}, 'params.prompts'),
    ({'runner': {'docker': {'image': 'x', 'compose_files': ['/x']}}}, 'alternatives'),
    ({'range': {'limit': -1}}, 'range.limit'),
    ({'runner': {'jvm': {'javac': '0g'}}}, 'runner.jvm.javac'),
])
def test_invalid(minimal, patch, key):
    minimal.update(patch)
    with pytest.raises(ConfigError, match=key):
        validate(minimal)


def test_hash_boundaries_and_key_order(minimal):
    c = validate(minimal)
    modified = deepcopy(c)
    modified['population']['matching'] = 'subsample-to-dev'
    assert [stage_hash(c, s) != stage_hash(modified, s) for s in STAGES] == [False]*2+[True]*4
    modified = deepcopy(c)
    modified['coverage']['at_anchor'] = False
    assert [stage_hash(c, s) != stage_hash(modified, s) for s in STAGES] == [False]*4+[True]*2
    assert stage_hash(c, 'report') == stage_hash(dict(reversed(list(as_written(c).items()))), 'report')


def test_generated_exclusions_are_optional_and_hash_only_generate_onward(minimal):
    minimal['generators'] = [dict(name='o', method='ouedraogo', impl='native')]
    original = validate(minimal)
    assert 'exclude' not in original['population']
    for exclude in ({}, {'o':['com.example.Test#method', 'generated/o/round1/sources/Test.java']}):
        changed = validate({**minimal, 'population':{'exclude':exclude}})
        assert [stage_hash(original, s) != stage_hash(changed, s) for s in STAGES] == [False]*2+[True]*4


@pytest.mark.parametrize('exclude', [[], {'missing':['p.Test']}, {'o':'p.Test'}, {'o':None},
    {'o':[1]}, {'o':['']}, {'o':['p.Test', 'p.Test']}, {'o':['../Test.java']},
    {'o':['/tmp/Test.java']}, {'o':['generated//Test.java']}, {'o':['p.Test#']},
    {'o':['p.Test#method()']}, {'o':['*.java']}, {'o':['p.Test#one#two']}])
def test_invalid_generated_exclusions(minimal, exclude):
    minimal.update(generators=[dict(name='o', method='ouedraogo', impl='native')], population={'exclude':exclude})
    with pytest.raises(ConfigError, match='population.exclude'):
        validate(minimal)


def test_unmapped_policy_invalidates_prepare_and_later_stages(minimal):
    config = validate(minimal)
    changed = validate({**minimal, 'dev': {'unmapped': 'exclude'}})
    assert changed['dev']['unmapped'] == 'exclude'
    assert all(stage_hash(config, stage) != stage_hash(changed, stage) for stage in STAGES)


@pytest.mark.parametrize('name', ['dev-unmapped', 'Dev-Unmapped'])
@pytest.mark.parametrize('policy', ['error', 'exclude'])
def test_developer_group_cannot_overwrite_shared_unmapped_audit(minimal, name, policy):
    minimal['dev'] = {'groups': [{'name': name}], 'unmapped': policy}
    with pytest.raises(ConfigError, match=r'dev.groups\[0\].name:.*reserved.*audit'):
        validate(minimal)


@pytest.mark.parametrize('denominator,start', [('project',3),('coverage-scoped',1)])
def test_environment_settings_invalidate_scope_only_for_coverage_denominators(minimal,denominator,start):
    minimal['dev']={'groups':[{'name':'dev','denominator':denominator}]}
    c=validate(minimal)
    modified=deepcopy(c)
    modified['survival']['environment_errors']['patterns']=['java.net.BindException']
    assert [stage_hash(c,s)!=stage_hash(modified,s) for s in STAGES]==[False]*start+[True]*(6-start)


def test_duplicate_yaml_and_secret_not_echoed(tmp_path):
    path = tmp_path / 'experiment.yaml'
    path.write_text('name: a\nname: b\n')
    with pytest.raises(ConfigError, match='duplicate'):
        load(path)
    path.write_text('name: [DO_NOT_ECHO_SECRET\n')
    with pytest.raises(ConfigError) as exc:
        load(path)
    assert 'DO_NOT_ECHO_SECRET' not in str(exc.value)


def test_template_is_complete_valid_yaml():
    path = Path(__file__).parents[1] / 'src/test_survival/experiment-template.yaml'
    validate(yaml.safe_load(path.read_text()))


def test_acceptance_example_stage_hashes_are_pinned():
    path = Path(__file__).parents[1] / 'examples/jsv-run2/experiment.yaml'
    config = load(path)
    assert as_written(config) == yaml.safe_load(path.read_text())
    assert {stage: stage_hash(config, stage) for stage in STAGES} == EXAMPLE_HASHES


def test_counting_at_generate_changes_every_hash_after_prepare():
    """Results of the screen stage counted only the tests that passed it: scope
    (whose Dev rule now keeps every test that ran at t) and every later stage
    run again, while the generated sources are reused."""
    config = load(Path(__file__).parents[1] / 'examples/jsv-run2/experiment.yaml')
    assert 'screen' not in STAGES
    assert all(stage_hash(config, stage) != hashed for stage, hashed in SCREEN_STAGE_HASHES.items() if stage in STAGES)


def test_measuring_t_in_survive_changes_only_survive_cover_and_report_hashes():
    """Results of the control stage measured index 0 elsewhere: a completed survive
    of that tool runs again, while generation and screening are reused."""
    config = load(Path(__file__).parents[1] / 'examples/jsv-run2/experiment.yaml')
    assert 'control' not in STAGES
    assert {stage: stage_hash(config, stage) for stage in CONTROL_STAGE_HASHES}.keys() == CONTROL_STAGE_HASHES.keys()
    assert all(stage_hash(config, stage) != hashed for stage, hashed in CONTROL_STAGE_HASHES.items())


def test_following_the_methods_passing_at_t_changes_only_survive_cover_and_report_hashes():
    """Results of the tool that kept every frozen method in the survival
    denominator and in coverage are aggregated again; generation is reused."""
    from test_survival.config import FOLLOWED_RULE, stage_inputs
    config = load(Path(__file__).parents[1] / 'examples/jsv-run2/experiment.yaml')
    assert FOLLOWED_RULE == 'passing-at-t'
    assert all(stage_hash(config, stage) != hashed for stage, hashed in WHOLE_FROZEN_HASHES.items())
    assert ['followed_rule' in stage_inputs(config, stage) for stage in STAGES] == [False]*3 + [True]*3


@pytest.mark.parametrize('value', ['stop', 'exclude', None])
def test_removed_control_failures_setting_names_the_last_supporting_commit(value):
    with pytest.raises(ConfigError, match='survival.control_failures was removed.*4cc0b43'):
        validate(dict(name='fixture', anchor='t', project={'repo':'/repo'}, survival={'control_failures':value}))


def test_new_optional_defaults_do_not_change_existing_hashes(monkeypatch):
    monkeypatch.setitem(SCHEMA['scope'], 'future_optional', Field(str, 'new-default'))
    config = load(Path(__file__).parents[1] / 'examples/jsv-run2/experiment.yaml')
    assert config['scope']['future_optional'] == 'new-default'
    assert {stage: stage_hash(config, stage) for stage in STAGES} == EXAMPLE_HASHES


@pytest.mark.parametrize('rank_by', ['change-count', 'method-count'])
def test_explicit_rank_by_affects_scope_and_later_hashes(rank_by):
    config = load(Path(__file__).parents[1] / 'examples/jsv-run2/experiment.yaml')
    config['scope']['rank_by'] = rank_by
    assert [stage_hash(config, stage) != EXAMPLE_HASHES[stage] for stage in STAGES] == [False] + [True]*5


def test_yaml_roundtrip_keeps_omitted_defaults_omitted(minimal):
    config = validate(minimal)
    assert yaml.safe_load(yaml.safe_dump(config)) == minimal
    clone = deepcopy(config)
    clone['scope'].update(rank_by='change-count')
    assert as_written(clone)['scope'] == {'rank_by': 'change-count'}
    assert as_written(config) == minimal


def test_explicit_null_keeps_written_value_when_execution_fills_display(minimal):
    minimal['generators'] = [{'name': 'k', 'tool_path': '/k', 'display': None}]
    config = validate(minimal)
    assert config['generators'][0]['display'] == 'k'
    assert as_written(config) == minimal
    config['generators'][0]['display'] = 'k'
    assert as_written(config)['generators'][0]['display'] == 'k'



def test_original_written_hashes_are_still_pinned_without_accepting_removed_keys():
    raw=yaml.safe_load((Path(__file__).parent/'fixtures/jsv-run2-original.yaml').read_text())
    hashes={stage:stage_hash(raw,stage) for stage in STAGES}
    assert hashes['prepare']==ORIGINAL_HASHES['prepare']
    # Its scope and generate results counted only screened tests, and its
    # survive, cover and report results were measured under the cumulative rule.
    assert all(hashes[stage]!=ORIGINAL_HASHES[stage] for stage in STAGES[1:])
    with pytest.raises(ConfigError,match='cumulative-fixed-denominator was removed'):
        validate(raw)
    raw['survival']['definition']='per-commit-fixed-denominator';raw['coverage']['groups']='executed'
    with pytest.raises(ConfigError,match='screen was removed.*90066f8'):
        validate(deepcopy(raw))
    raw['population']={k:v for k,v in raw.pop('screen').items() if k in ('dedup','matching','exclude')}
    with pytest.raises(ConfigError,match='dev_cache|retry_on_zero_compile'):
        validate(raw)


def test_cumulative_rule_values_fail_validation_naming_the_last_supporting_commit(minimal):
    for section,key,removed,current in [('survival','definition','cumulative-fixed-denominator','per-commit-fixed-denominator'),
                                        ('coverage','groups','alive-entering','executed')]:
        with pytest.raises(ConfigError,match=f'{section}.{key}: {removed} was removed.*{current}.*b1174d6'):
            validate({**minimal,section:{key:removed}})
        assert validate({**minimal,section:{key:current}})[section][key]==current
    assert validate(minimal)['survival']['definition']=='per-commit-fixed-denominator'
    assert validate(minimal)['coverage']['groups']=='executed'


def test_per_commit_rule_keeps_prepare_through_generate_hashes():
    """Generated tests and developer baselines of experiments run under the
    cumulative rule stay importable: only survive, cover and report change."""
    path=Path(__file__).parents[1]/'examples/jsv-run2/experiment.yaml'
    current=yaml.safe_load(path.read_text())
    assert current['survival']['definition']=='per-commit-fixed-denominator' and current['coverage']['groups']=='executed'
    old=deepcopy(current);old['survival']['definition']='cumulative-fixed-denominator';old['coverage']['groups']='alive-entering'
    changed=[stage_hash(old,stage)!=stage_hash(current,stage) for stage in STAGES]
    assert changed==[False]*3+[True]*3
    # CUMULATIVE_RULE_HASHES are what b1174d6 computed for the old values.
    assert all(stage_hash(old,stage)!=CUMULATIVE_RULE_HASHES[stage] for stage in CUMULATIVE_RULE_HASHES)


def test_survival_rule_is_part_of_the_stage_identity_when_the_yaml_omits_it(minimal):
    """The rule is a default: a YAML that names neither key must not let a run
    completed under the cumulative rule pass as current."""
    # Values b1174d6 computed for this configuration.
    before={**{stage:'d6a0e38d6161292df23ab9d1029770daf2476d8208328310a79d5e3c415bfe49' for stage in STAGES[:5]},
            'report':'34c7dc3680bd77490e4d425ffce552f45e56e92ffd333092cd88e791490be089'}
    for hashed in (stage_hash,legacy_stage_hash):
        changed=[hashed(minimal,stage)!=before[stage] for stage in STAGES]
        # prepare is unchanged; scope and generate changed with the population
        # rule (the screen stage removed), and the later stages with both rules.
        assert changed==[False]+[True]*5


@pytest.mark.parametrize('root',[None,[],3,'text'])
def test_a_root_that_is_not_a_mapping_is_a_configuration_error(root):
    with pytest.raises(ConfigError,match='config: expected a mapping'):
        validate(root)


@pytest.mark.parametrize('patch,key', [
    ({'dev':{'groups':[]}},'dev.groups'),
    ({'dev':{'groups':[{'name':'a'},{'name':'a'}]}},'name'),
    ({'dev':{'groups':[{'name':'a','derive_from':'missing'}]}},'derive_from'),
    ({'dev':{'groups':[{'name':'a','derive_from':'b'},{'name':'b','derive_from':'a'}]}},'cycle'),
    ({'dev':{'groups':[{'name':'a'}],'denominator':'project'}},'dev'),
    ({'dev':{'groups':[{'name':'k'}]},'generators':[{'name':'k','tool_path':'/k'}]},'name'),
    ({'survival':{'dev_cache':'none'}},'dev_cache'),
    ({'generators':[{'name':'k','tool_path':'/k','rounds':{'retry_on_zero_compile':0}}]},'retry_on_zero_compile'),
    ({'project':{'repo':'/p','test_framework':'testng'}},'test_framework'),
    ({'range':{'skip_untouched':'test-only'}},'skip_untouched'),
    ({'survival':{'environment_errors':{'patterns':['']}}},'patterns'),
    ({'survival':{'environment_errors':{'max_reruns':-1}}},'max_reruns'),
    ({'survival':{'environment_errors':{'backoff_seconds':-1}}},'backoff_seconds'),
    ({'generators':[{'name':'k','tool_path':'/k','docker':{'image':'x','compose_files':['y']}}]},'docker'),
])
def test_revised_schema_validation(minimal,patch,key):
    minimal.update(patch)
    with pytest.raises(ConfigError,match=key):validate(minimal)


def test_new_defaults_and_generator_override_do_not_mutate_runner(minimal):
    from test_survival.config import generator_config
    minimal['runner']={'docker':{'image':'runner:25'}}
    minimal['generators']=[{'name':'k','tool_path':'/k','docker':{'compose_files':['/k/compose.yml']}}]
    config=validate(minimal)
    assert config['project']['test_framework']=='auto'
    assert config['range']['skip_untouched']=='none'
    assert config['survival']['environment_errors']=={'patterns':[],'max_reruns':3,'backoff_seconds':5}
    assert config['generators'][0]['rounds']['stop_after_zero_compile']==2
    effective=generator_config(config,config['generators'][0])
    assert effective['runner']['docker']['compose_files']==['/k/compose.yml']
    assert effective['runner']['docker']['image'] is None
    assert config['runner']['docker']['image']=='runner:25'
    assert as_written(config)==minimal


def test_optional_env_file_and_maven_volume_defaults_preserve_written_hashes(minimal):
    config = validate(minimal)
    assert config['model']['env_file'] is None
    assert config['runner']['docker']['m2_volume'] == 'survival-m2'
    assert as_written(config) == minimal
    assert all(stage_hash(config, stage) == stage_hash(minimal, stage) for stage in STAGES)


def test_home_paths_expand_without_changing_written_hashes(tmp_path, monkeypatch):
    import os.path
    raw = {'name': 'portable', 'anchor': 't', 'project': {'repo': '~/project'},
           'model': {'env_file': '~/private/model.env'},
           'runner': {'docker': {'compose_files': ['~/compose.yml'], 'env_file': '~/docker.env',
                                 'mounts': {'~/project': '/repo'}},
                      'reuse': {'checkouts': '~/checkouts', 'classpath_cache': '~/classpaths'}},
           'generators': [{'name': 'k', 'tool_path': '~/KTester',
                           'docker': {'compose_files': ['~/KTester/compose.yml'],
                                      'mounts': {'~/KTester': '/work'}, 'env_file': '~/tool.env'}}]}
    original_expand = os.path.expanduser
    for user_dir in (tmp_path/'first-user', tmp_path/'second-user'):
        user_dir.mkdir()
        (user_dir/'experiment.yaml').write_text(yaml.safe_dump(raw))
        monkeypatch.setattr(os.path, 'expanduser', lambda path: str(user_dir) if path == '~' else str(user_dir/path[2:]) if path.startswith('~/') else original_expand(path))
        config = load('~/experiment.yaml')
        assert config['project']['repo'] == str(user_dir/'project')
        assert config['model']['env_file'] == str(user_dir/'private/model.env')
        assert config['runner']['docker']['compose_files'] == [str(user_dir/'compose.yml')]
        assert config['runner']['docker']['mounts'] == {str(user_dir/'project'): '/repo'}
        assert config['runner']['docker']['env_file'] == str(user_dir/'docker.env')
        assert config['runner']['reuse'] == {'checkouts': str(user_dir/'checkouts'), 'classpath_cache': str(user_dir/'classpaths')}
        assert config['generators'][0]['tool_path'] == str(user_dir/'KTester')
        assert config['generators'][0]['docker']['mounts'] == {str(user_dir/'KTester'): '/work'}
        assert config['generators'][0]['docker']['compose_files'] == [str(user_dir/'KTester/compose.yml')]
        assert config['generators'][0]['docker']['env_file'] == str(user_dir/'tool.env')
        assert as_written(config) == as_written(deepcopy(config)) == raw
        assert yaml.safe_load(yaml.safe_dump(config)) == raw
        assert all(stage_hash(config, s) == stage_hash(raw, s) for s in STAGES)
        clone = deepcopy(config)
        clone['runner']['docker']['mounts'][str(user_dir/'project')] = '/changed'
        assert as_written(clone)['runner']['docker']['mounts'] == {'~/project': '/changed'}
        clone['runner']['docker']['compose_files'].append('/another.yml')
        assert as_written(clone)['runner']['docker']['compose_files'] == ['~/compose.yml', '/another.yml']
        clone['runner']['docker']['compose_files'].reverse()
        assert as_written(clone)['runner']['docker']['compose_files'] == ['/another.yml', '~/compose.yml']
        clone['runner']['docker']['mounts']['~/project'] = '/other'
        assert clone['runner']['docker']['mounts'] == {str(user_dir/'project'): '/other'}
        assert as_written(clone)['runner']['docker']['mounts'] == {'~/project': '/other'}
        clone['runner']['docker']['mounts']['~/new'] = '/new'
        assert clone['runner']['docker']['mounts'][str(user_dir/'new')] == '/new'
        assert as_written(clone)['runner']['docker']['mounts']['~/new'] == '/new'
        mounts = deepcopy(clone['runner']['docker']['mounts'])
        assert mounts.setdefault('~/new', '/ignored') == '/new'
        assert mounts.get('~/new') == '/new'
        assert '~/new' in mounts
        assert mounts.pop('~/new') == '/new'
        del mounts['~/project']
        assert as_written(mounts) == {}


@pytest.mark.parametrize('volume', ['/tmp/m2', 'volume:/root/.m2', '../m2', 'bad name', 'm', ''])
def test_maven_volume_requires_a_name(minimal, volume):
    minimal['runner'] = {'docker': {'m2_volume': volume}}
    with pytest.raises(ConfigError, match='m2_volume'):
        validate(minimal)


@pytest.mark.parametrize('patch,field', [
    ({'project': {'repo': '~unresolvable/repo'}}, 'project.repo'),
    ({'model': {'env_file': '~unresolvable/key.env'}}, 'model.env_file'),
    ({'runner': {'reuse': {'checkouts': '~unresolvable/checkouts'}}}, 'runner.reuse.checkouts'),
    ({'runner': {'docker': {'compose_files': ['~unresolvable/compose.yml']}}}, 'runner.docker.compose_files'),
    ({'runner': {'docker': {'mounts': {'~unresolvable/project': '/repo'}}}}, 'runner.docker.mounts'),
    ({'generators': [{'name': 'k', 'tool_path': '~unresolvable/KTester'}]}, 'generators[0].tool_path'),
])
def test_unresolvable_home_reports_configuration_field(minimal, monkeypatch, patch, field):
    def unavailable(path):
        raise RuntimeError('Could not determine home directory.')
    monkeypatch.setattr(Path, 'expanduser', unavailable)
    minimal.update(patch)
    with pytest.raises(ConfigError) as error:
        validate(minimal)
    assert str(error.value).startswith(field+': cannot expand home directory')


def test_unresolvable_experiment_path_is_a_config_error(monkeypatch):
    def unavailable(path):
        raise RuntimeError('Could not determine home directory.')
    monkeypatch.setattr(Path, 'expanduser', unavailable)
    with pytest.raises(ConfigError, match='experiment path: cannot expand home directory'):
        load('~unresolvable/experiment.yaml')


@pytest.mark.parametrize('keys,value', [
    (('runner', 'workers', 'build'), 9),
    (('runner', 'workers', 'survive'), 2),
    (('runner', 'workers', 'cover'), 6),
    (('runner', 'reuse', 'checkouts'), '/other/checkouts'),
    (('runner', 'reuse', 'classpath_cache'), '/other/classpath'),
    (('runner', 'docker', 'mounts'), {'/other/repo': '/repo'}),
    (('runner', 'docker', 'env_file'), '/private/other.env'),
    (('model', 'env_file'), '/private/model.env'),
])
def test_operational_settings_do_not_change_any_stage_hash(minimal, keys, value):
    config = validate(minimal)
    before = as_written(config)
    changed = deepcopy(config)
    parent = changed
    for key in keys[:-1]:
        parent = parent[key]
    parent[keys[-1]] = value
    assert all(stage_hash(config, stage) == stage_hash(changed, stage) for stage in STAGES)
    assert as_written(config) == before
    assert parent[keys[-1]] == value  # Filtering must not mutate execution settings.


@pytest.mark.parametrize('keys,value', [
    (('docker', 'image'), 'jdk:25'),
    (('docker', 'compose_files'), ['/runner/compose.yml']),
    (('timeouts', 'build'), 900),
    (('timeouts', 'compile'), 600),
    (('timeouts', 'test_class'), 200),
    (('jvm', 'launcher'), '2g'),
    (('jvm', 'javac'), '1g'),
    (('jvm', 'jacoco'), '2g'),
])
def test_result_affecting_runner_settings_still_change_hashes(minimal, keys, value):
    config = validate(minimal)
    changed = deepcopy(config)
    changed['runner'][keys[0]][keys[1]] = value
    assert all(stage_hash(config, stage) != stage_hash(changed, stage) for stage in STAGES)


def test_generator_docker_override_ignores_only_host_wiring(minimal):
    minimal['generators'] = [{'name': 'k', 'tool_path': '/k', 'docker': {'image': 'jdk:17'}}]
    config = validate(minimal)
    changed = deepcopy(config)
    changed['generators'][0]['docker'].update(mounts={'/host': '/repo'}, env_file='/host.env')
    assert all(stage_hash(config, stage) == stage_hash(changed, stage) for stage in STAGES)
    assert stage_hash(config, 'generate', 'k') == stage_hash(changed, 'generate', 'k')
    changed['generators'][0]['docker']['image'] = 'jdk:25'
    assert stage_hash(config, 'generate', 'k') != stage_hash(changed, 'generate', 'k')


def ouedraogo(params):
    return {'name': 'o', 'method': 'ouedraogo', 'impl': 'native', 'params': params}


def test_ouedraogo_workers_is_kept_out_of_config_unless_written(minimal):
    absent = validate({**minimal, 'generators': [ouedraogo({})]})
    assert 'workers' not in absent['generators'][0]['params']
    written = validate({**minimal, 'generators': [ouedraogo({'workers': 8})]})
    assert written['generators'][0]['params']['workers'] == 8
    for stage in STAGES[:2]:
        assert stage_hash(absent, stage) == stage_hash(written, stage)


@pytest.mark.parametrize('value', [0, 'eight'])
def test_ouedraogo_workers_must_be_positive_integer(minimal, value):
    with pytest.raises(ConfigError, match='params.workers'):
        validate({**minimal, 'generators': [ouedraogo({'workers': value})]})


def test_model_request_is_sent_as_written_and_hashed_only_when_written(minimal):
    absent = validate(minimal)
    assert absent['model']['request'] == {} and 'model' not in as_written(absent)
    empty = validate({**minimal, 'model': {'request': {}}})
    assert {s: stage_hash(empty, s) for s in STAGES} == {s: stage_hash(absent, s) for s in STAGES}
    fields = {'provider': {'quantizations': ['fp8'], 'allow_fallbacks': True}, 'reasoning': {'effort': 'high'}}
    written = validate({**minimal, 'model': {'request': fields}})
    assert written['model']['request'] == fields
    assert as_written(written)['model'] == {'request': fields}
    # What the model is asked decides what is generated, and nothing before it.
    assert [stage_hash(absent, s) != stage_hash(written, s) for s in STAGES] == [False]*2+[True]*4
    other = validate({**minimal, 'model': {'request': {**fields, 'provider': {'quantizations': ['bf16']}}}})
    assert stage_hash(other, 'generate') != stage_hash(written, 'generate')
    # Keys that are numbers in quotes are strings: sent and hashed as written, at any depth.
    quoted = validate({**minimal, 'model': {'request': {'logit_bias': {'123': 4, '456': 2}, 'stop': [{'7': [{'8': 1}]}]}}})
    assert quoted['model']['request']['logit_bias'] == {'123': 4, '456': 2}
    assert stage_hash(quoted, 'generate') != stage_hash(absent, 'generate')


@pytest.mark.parametrize('request_fields, message', [
    ({'temperature': 0}, 'model.request.temperature: set by the generators themselves'),
    ({'messages': []}, 'model.request.messages'),
    ({'max_tokens': 10}, 'model.request.max_tokens'),
    ({'response_format': {'type': 'json_object'}}, 'model.request.response_format'),
    ({'top_p': 1}, 'model.request.top_p'),
    ({1: 'x'}, 'model.request: keys must be nonempty strings'),
    ({' ': 'x'}, 'model.request: keys must be nonempty strings'),
    ({'seed': float('nan')}, 'model.request: expected values that JSON can hold'),
    ('fp8', 'model.request'),
    # YAML reads an unquoted 123 as a number: JSON would send it as "123", and a mapping of both kinds cannot be hashed.
    ({'logit_bias': {123: 4, '456': 2}}, r'model\.request\.logit_bias: the key 123 is not a string; write it in quotes'),
    ({'logit_bias': {123: 4, '123': 2}}, r'model\.request\.logit_bias: the key 123 is not a string'),
    ({'provider': {'order': [{'name': 'a'}, {'limits': {True: 1}}]}}, r'model\.request\.provider\.order\[1\]\.limits: the key True'),
    ({'metadata': {None: 'x'}}, r'model\.request\.metadata: the key None'),
])
def test_model_request_refuses_what_a_generator_sets_and_what_json_cannot_hold(minimal, request_fields, message):
    with pytest.raises(ConfigError, match=message):
        validate({**minimal, 'model': {'request': request_fields}})
