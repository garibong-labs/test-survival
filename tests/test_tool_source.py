"""An author tool's checkout must be the repository, commit and branch the configuration names."""
import subprocess

import pytest

from test_survival.config import ConfigError, stage_hash, validate
from test_survival.io import read_json, write_csv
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


@pytest.mark.parametrize('fork_fixed', [False, True])
def test_testpilot_copy_keeps_a_fork_fix(tmp_path, monkeypatch, checkout, fork_fixed):
    """A fork that committed its own null-content fix is built unchanged."""
    from test_survival.js.generators import testpilot
    original = ('    for (const choice of json.choices) {\n'
                '      const content = choice.message.content;\n      completions.add(content);\n    }\n')
    fixed = ('    for (const choice of json.choices) {\n      const content = choice.message.content;\n'
             '      if (content === null) {\n        completions.add("");\n        continue;\n      }\n'
             '      completions.add(content);\n    }\n')
    (checkout/'src').mkdir()
    (checkout/'src/chatmodel.ts').write_text(fixed if fork_fixed else original)
    git(checkout, 'add', 'src')
    git(checkout, '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-q', '-m', 'chat model')
    config = validate({'name': 'js', 'anchor': 'v1', 'survival': {'execution': 'batch'},
                       'project': {'repo': '/p', 'language': 'javascript', 'build': 'auto'},
                       'generators': [group(checkout)]})
    generator = testpilot.TestPilotJavaScript(tmp_path, config, config['generators'][0])
    monkeypatch.setattr(generator.adapter, 'execute', lambda *args, **kw: {'exit_code': 0, 'log': 'unused'})
    target, marker = generator.tool()
    built = (target/'src/chatmodel.ts').read_text()
    assert marker['changes'] == ([] if fork_fixed else ['skip response choices without text content'])
    assert built == (fixed if fork_fixed else original.replace(*testpilot.NULL_CONTENT))
