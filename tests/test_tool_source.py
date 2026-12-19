"""An author tool's checkout must be the repository, commit and branch the configuration names."""
import subprocess

import pytest

from test_survival.config import ConfigError, stage_hash, validate
from test_survival.io import read_json, write_csv, write_json
from test_survival.tool_source import ToolSourceError, check, normalize, verify

FORK = 'https://github.com/example/tool-fork'
UPSTREAM = 'https://github.com/upstream/tool.git'


def git(path, *args):
    return subprocess.run(['git', '-C', str(path), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def checkout(tmp_path):
    path = tmp_path/'tool'
    path.mkdir()
    git(path, 'init', '-q', '-b', 'main')
    (path/'run.js').write_text('original\n')
    git(path, 'add', 'run.js')
    git(path, '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-q', '-m', 'tool')
    git(path, 'remote', 'add', 'origin', 'https://user:secret@github.com/Example/Tool-Fork.git')
    git(path, 'remote', 'add', 'upstream', UPSTREAM)
    return path


def group(path, **extra):
    return dict(name='tp', method='testpilot', impl='author-tool', tool_path=str(path), **extra)


def test_addresses_compare_across_spellings():
    spellings = ['https://github.com/Example/Tool-Fork.git', 'git@github.com:example/tool-fork.git',
                 'ssh://git@github.com/example/tool-fork', 'https://token@github.com/example/tool-fork/']
    assert {normalize(s) for s in spellings} == {'github.com/example/tool-fork'}
    assert normalize(UPSTREAM) != normalize(FORK)
    assert normalize('https://github.com:443/example/tool-fork') == normalize('ssh://git@github.com:22/example/tool-fork.git')
    assert normalize('https://git.example.test:8443/org/tool') != normalize('https://git.example.test:9443/org/tool.git')
    assert normalize('https://git.example.test:8443/org/tool') != normalize('https://git.example.test/org/tool')


def test_matching_checkout_is_recorded_without_credentials(tmp_path, checkout):
    head = git(checkout, 'rev-parse', 'HEAD')
    (checkout/'untracked.log').write_text('the tool may write files it does not track')
    checked = verify(tmp_path/'exp', {'generators': [group(checkout, tool_repo=FORK, tool_commit=head[:8].upper())]})
    record = read_json(tmp_path/'exp/results/tool-sources.json')
    assert record == checked
    assert record['tp']['tool_commit'] == head and record['tp']['remote'] == 'origin'
    assert record['tp']['remote_url'] == 'https://github.com/Example/Tool-Fork.git'
    assert 'secret' not in (tmp_path/'exp/results/tool-sources.json').read_text()


@pytest.mark.parametrize('settings, message', [
    ({}, 'tool_repo and tool_commit must be set'),
    ({'tool_repo': FORK}, 'tool_commit must be set'),
    ({'tool_repo': 'https://github.com/other/tool', 'tool_commit': 'HEAD'}, 'no remote of the checkout'),
    ({'tool_repo': FORK, 'tool_commit': '0000000'}, 'not tool_commit 0000000'),
])
def test_mismatches_stop(checkout, settings, message):
    settings = {k: git(checkout, 'rev-parse', 'HEAD') if v == 'HEAD' else v for k, v in settings.items()}
    with pytest.raises(ToolSourceError, match=message) as error:
        check(group(checkout, **settings))
    assert 'secret' not in str(error.value)


def test_upstream_checkout_stops(tmp_path):
    """The case this check exists for: the original repository checked out instead of the fork."""
    path = tmp_path/'upstream-clone'
    path.mkdir()
    git(path, 'init', '-q')
    git(path, '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-q', '--allow-empty', '-m', 'upstream')
    git(path, 'remote', 'add', 'origin', UPSTREAM)
    with pytest.raises(ToolSourceError, match='remotes: origin https://github.com/upstream/tool.git'):
        check(group(path, tool_repo=FORK, tool_commit=git(path, 'rev-parse', 'HEAD')))


def test_tracked_changes_stop(checkout):
    (checkout/'run.js').write_text('changed locally\n')
    with pytest.raises(ToolSourceError, match=r'uncommitted changes to tracked files \(run.js\)'):
        check(group(checkout, tool_repo=FORK, tool_commit=git(checkout, 'rev-parse', 'HEAD')))


def test_branch_must_hold_the_commit(checkout):
    head = git(checkout, 'rev-parse', 'HEAD')
    settings = group(checkout, tool_repo=FORK, tool_commit=head, tool_branch='tool/runtime')
    with pytest.raises(ToolSourceError, match='not on branch tool/runtime'):
        check(settings)
    git(checkout, 'update-ref', 'refs/remotes/upstream/tool/runtime', head)
    with pytest.raises(ToolSourceError, match='not on branch tool/runtime'):
        check(settings)  # the branch of another remote does not count
    git(checkout, 'update-ref', 'refs/remotes/origin/tool/runtime', head)
    assert check(settings)['tool_branch'] == 'tool/runtime'


def test_configuration_fields_and_stage_hashes():
    base = {'name': 's', 'project': {'repo': '/p'}, 'anchor': 'v1',
            'generators': [{'name': 'k', 'method': 'ktester', 'impl': 'author-tool', 'tool_path': '/k'}]}
    sourced = {**base, 'generators': [{**base['generators'][0], 'tool_repo': FORK, 'tool_commit': 'abc1234',
                                       'tool_branch': 'tool/runtime'}]}
    plain, stated = validate(base), validate(sourced)
    assert stated['generators'][0]['tool_commit'] == 'abc1234'
    # Stating the source never repeats a stage of an existing experiment.
    for stage in ('prepare', 'scope', 'generate', 'survive', 'cover', 'report'):
        assert stage_hash(plain, stage) == stage_hash(stated, stage)
    assert stage_hash(plain, 'generate', 'k') == stage_hash(stated, 'generate', 'k')
    with pytest.raises(ConfigError, match='tool_commit: expected a commit hash'):
        validate({**base, 'generators': [{**base['generators'][0], 'tool_commit': 'main'}]})
    with pytest.raises(ConfigError, match='tool_repo: only for author-tool'):
        validate({**base, 'generators': [{'name': 'o', 'method': 'ouedraogo', 'impl': 'native', 'tool_repo': FORK}]})


def test_native_generators_need_no_source(tmp_path):
    config = validate({'name': 's', 'project': {'repo': '/p'}, 'anchor': 'v1',
                       'generators': [{'name': 'o', 'method': 'ouedraogo', 'impl': 'native'}]})
    assert verify(tmp_path, config) == {}
    assert not (tmp_path/'results/tool-sources.json').exists()


def test_generation_stops_before_the_tool_runs(tmp_path, monkeypatch, checkout):
    from test_survival.js.stages import generate
    config = validate({'name': 'js', 'anchor': 'v1', 'survival': {'execution': 'batch'},
                       'project': {'repo': '/p', 'language': 'javascript', 'build': 'auto'},
                       'generators': [group(checkout, tool_repo=UPSTREAM.replace('upstream', 'someone'),
                                            tool_commit=git(checkout, 'rev-parse', 'HEAD'))]})
    write_csv(tmp_path/'dev/dev-denominator.csv', [], ['id'])
    monkeypatch.setitem(generate.IMPLEMENTATIONS, 'testpilot', lambda *args: pytest.fail('the tool ran'))
    with pytest.raises(ToolSourceError, match='no remote of the checkout'):
        generate.run(tmp_path, config)


def test_configured_credentials_are_refused_and_never_echoed(tmp_path, checkout):
    base = {'name': 's', 'project': {'repo': '/p'}, 'anchor': 'v1'}
    head = git(checkout, 'rev-parse', 'HEAD')
    for secret in ('https://user:dummy-secret@github.com/example/tool-fork',
                   ' https://user:dummy-secret@github.com/example/tool-fork',  # a quoted YAML value with padding
                   'HTTPS://dummy-secret@github.com/example/tool-fork\n'):
        with pytest.raises(ConfigError) as error:
            validate({**base, 'generators': [{'name': 'k', 'method': 'ktester', 'impl': 'author-tool', 'tool_path': '/k',
                                              'tool_repo': secret}]})
        assert 'dummy-secret' not in str(error.value)
        # A mapping that bypassed validation is still scrubbed, on success and on mismatch.
        verify(tmp_path/'exp', {'generators': [group(checkout, tool_repo=secret, tool_commit=head)]})
        assert 'dummy-secret' not in (tmp_path/'exp/results/tool-sources.json').read_text()
        with pytest.raises(ToolSourceError) as error:
            check(group(checkout, tool_repo=secret.replace('tool-fork', 'other'), tool_commit=head))
        assert 'dummy-secret' not in str(error.value)


def test_remotes_are_read_by_name(tmp_path, checkout):
    """`git remote -v` adds a filter column for a partial clone and splits paths with spaces."""
    git(checkout, 'config', 'remote.origin.promisor', 'true')
    git(checkout, 'config', 'remote.origin.partialclonefilter', 'blob:none')
    git(checkout, 'remote', 'add', 'backup', str(tmp_path/'a folder with spaces'))
    assert 'blob:none' in git(checkout, 'remote', '-v')
    checked = check(group(checkout, tool_repo=FORK, tool_commit=git(checkout, 'rev-parse', 'HEAD')))
    assert checked['remote'] == 'origin'


@pytest.mark.parametrize('language', ['java', 'javascript'])
def test_forced_generation_checks_before_moving_rounds(tmp_path, monkeypatch, checkout, language):
    if language == 'java':
        from test_survival.stages import generate
        from test_survival.adapters.java_maven import JavaMavenAdapter
        monkeypatch.setattr(JavaMavenAdapter, 'setup_runner', lambda self: None)
        settings = {'name': 's', 'anchor': 'v1', 'project': {'repo': '/p'},
                    'generators': [{'name': 'tp', 'method': 'ktester', 'impl': 'author-tool', 'tool_path': str(checkout)}]}
        (tmp_path/'work/ktester/tp').mkdir(parents=True)
    else:
        from test_survival.js.stages import generate
        settings = {'name': 'js', 'anchor': 'v1', 'survival': {'execution': 'batch'},
                    'project': {'repo': '/p', 'language': 'javascript', 'build': 'auto'}, 'generators': [group(checkout)]}
    config = validate(settings)  # an experiment configured before the source settings existed
    write_csv(tmp_path/'dev/dev-denominator.csv', [], ['id'])
    rounds = tmp_path/'generated/tp/rounds.json'
    rounds.parent.mkdir(parents=True)
    rounds.write_text('{"stopped": "max-rounds"}')
    with pytest.raises(ToolSourceError, match='tool_repo and tool_commit must be set'):
        generate.run(tmp_path, config, force=True)
    assert rounds.is_file() and not (tmp_path/'work/generation-history').exists()
    assert language == 'javascript' or (tmp_path/'work/ktester/tp').is_dir()


def test_policy_digest_ignores_source_overrides():
    from test_survival.policy.config import digest_options
    plain = {'set': [], 'generator_overrides': {'k': {'params': {'temperature': 0.2}}}}
    pinned = {'set': [], 'generator_overrides': {'k': {'params': {'temperature': 0.2}, 'tool_commit': 'abc1234'},
                                                 'other': {'tool_commit': 'def1234', 'tool_branch': 'b'}}}
    assert digest_options(pinned) == digest_options(plain)
    moved = {'set': [], 'generator_overrides': {'k': {'params': {'temperature': 0.2}, 'tool_commit': 'def1234'}}}
    assert digest_options(moved) == digest_options(plain)
    # An empty mapping written before source settings existed keeps its digest.
    assert digest_options({'generator_overrides': {'k': {}}}) == {'generator_overrides': {'k': {}}}


def test_another_port_is_another_repository(checkout):
    git(checkout, 'remote', 'set-url', 'origin', 'https://git.example.test:9443/org/tool.git')
    head = git(checkout, 'rev-parse', 'HEAD')
    with pytest.raises(ToolSourceError, match='no remote of the checkout'):
        check(group(checkout, tool_repo='https://git.example.test:8443/org/tool', tool_commit=head, tool_branch=None))
    assert check(group(checkout, tool_repo='https://git.example.test:9443/org/tool', tool_commit=head))['remote'] == 'origin'


def test_testpilot_copy_from_uncommitted_changes_is_rebuilt(tmp_path, monkeypatch, checkout):
    """The source check sees a clean checkout; the copy handed to the runner must be built from it."""
    from test_survival.js.generators import testpilot
    (checkout/'src').mkdir()
    (checkout/'src/chatmodel.ts').write_text('const content = choice.message.content;\n'
                                             'if (content === null) { completions.add(""); }\n')
    git(checkout, 'add', 'src')
    git(checkout, '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-q', '-m', 'chat model')
    head = check(group(checkout, tool_repo=FORK, tool_commit=git(checkout, 'rev-parse', 'HEAD')))['tool_commit']
    config = validate({'name': 'js', 'anchor': 'v1', 'survival': {'execution': 'batch'},
                       'project': {'repo': '/p', 'language': 'javascript', 'build': 'auto'}, 'generators': [group(checkout)]})
    generator = testpilot.TestPilotJavaScript(tmp_path, config, config['generators'][0])
    monkeypatch.setattr(generator.adapter, 'execute', lambda *args, **kw: {'exit_code': 0, 'log': 'unused'})
    target = generator.work/'tool'
    (target/'benchmark').mkdir(parents=True)
    (target/'benchmark/run.js').write_text('built from an edit that was later reverted')
    # Same commit and origin as the clean checkout; only the marker says it was built dirty.
    write_json(target/'survival-build.json', dict(commit=head, origin='https://github.com/Example/Tool-Fork.git',
                                                  source_dirty=True))
    built, marker = generator.tool()
    assert not (built/'benchmark/run.js').exists() and marker['source_dirty'] is False
