"""JavaScript projects: configuration, verdicts, generator helpers and an end-to-end run.

The end-to-end test needs Node.js and npm with registry access (it installs the
harness's pinned packages) and is marked javascript_integration.
"""
import csv
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

import pytest
import yaml

from test_survival.config import ConfigError, validate
from test_survival.js.common import classify, rewrite_imports, skip_reason, stem


@pytest.fixture(autouse=True)
def checkouts_made_by_hand(monkeypatch):
    """A test that writes a checkout folder itself has no extraction and no build behind it.

    Such a folder (no record that a commit was extracted into it, which every
    checkout of a run has), also one a test leaves out because nothing runs in
    it, is recorded as built when it is first used; any other checkout goes
    the way of the adapter.
    """
    from test_survival.js.adapter import JavaScriptAdapter
    recorded = JavaScriptAdapter._recorded

    def by_hand(self, index):
        extracted = (self.work/'checkout-records'/f'{index}.json').exists()
        if self._tree(index) is None and not extracted:
            return self.snapshot_tree(index)
        return recorded(self, index)

    by_hand.adapter = recorded  # for a test of a checkout that is on no record
    monkeypatch.setattr(JavaScriptAdapter, '_recorded', by_hand)


def javascript(**extra):
    data = {'name': 'js', 'project': {'repo': '/p', 'language': 'javascript', 'build': 'auto'}, 'anchor': 'v1',
            'survival': {'execution': 'batch'}}
    data.update(extra)
    return data


def test_javascript_configuration_and_generators():
    c = validate(javascript(generators=[
        {'name': 'o', 'method': 'ouedraogo', 'impl': 'native'},
        {'name': 'k', 'method': 'ktester', 'impl': 'native'},
        {'name': 't', 'method': 'testpilot', 'impl': 'author-tool', 'tool_path': '/tp'}]))
    assert c['javascript']['sources'] == ['src'] and c['javascript']['dev_runner'] == 'tap'
    assert c['javascript']['dev_mocha_ui'] == 'bdd'
    assert validate(javascript(javascript={'dev_runner': 'mocha', 'dev_mocha_ui': 'exports'}))['javascript']['dev_mocha_ui'] == 'exports'
    assert c['generators'][2]['params']['max_snippets'] == 3


@pytest.mark.parametrize('patch, message', [
    ({'survival': {'execution': 'legacy'}}, 'survival.execution'),
    ({'generators': [{'name': 'k', 'method': 'ktester', 'impl': 'author-tool', 'tool_path': '/k'}]}, 'not implemented for javascript'),
    ({'generators': [{'name': 't', 'method': 'testpilot', 'impl': 'native'}]}, 'not implemented for javascript'),
    ({'range': {'skip_untouched': 'module'}}, 'range.skip_untouched'),
    ({'javascript': {'sources': ['../src']}}, 'relative paths'),
    ({'javascript': {'dev_mocha_ui': 'qunit'}}, 'javascript.dev_mocha_ui'),
    ({'dev': {'groups': [{'name': 'dev'}, {'name': 'sub', 'derive_from': 'dev'}]}}, 'derived'),
])
def test_javascript_rejects_java_only_settings(patch, message):
    data = javascript()
    for key, value in patch.items():
        data[key] = {**data.get(key, {}), **value} if isinstance(value, dict) else value
    with pytest.raises(ConfigError, match=message):
        validate(data)


def test_java_generators_unchanged_for_java():
    with pytest.raises(ConfigError, match='not implemented for java'):
        validate({'name': 'j', 'project': {'repo': '/p'}, 'anchor': 'v1',
                  'generators': [{'name': 'k', 'method': 'ktester', 'impl': 'native'}]})


def test_rewrite_imports_forms():
    text = 'const a = require("../dist/x.js");\nimport b from \'../dist/x.js\';\nconst c = require("../dist/x.json");\n'
    rewritten, count = rewrite_imports(text, {'../dist/x.js': 'x'})
    assert count == 2
    assert 'require("x")' in rewritten and "from 'x'" in rewritten and '../dist/x.json' in rewritten


def test_skip_reason_watches_sources_and_dependencies():
    c = validate(javascript(range={'skip_untouched': 'main-sources'}))
    assert skip_reason(c, ['README.md']) is not None
    assert skip_reason(c, ['src/a.js']) is None
    assert skip_reason(c, ['src/a.d.ts', 'docs/x.md']) is not None
    assert skip_reason(c, ['yarn.lock']) is None
    assert skip_reason(validate(javascript()), ['README.md']) is None


def test_stem():
    assert stem('test/mean.test.js') == 'mean' and stem('a/b.spec.mjs') == 'b' and stem('src/sum.js') == 'sum'


def test_classify_states():
    expected = [dict(id=f'{f}::{n}', file=f) for f, n in
                [('a.js', 'x'), ('a.js', 'y'), ('b.js', 'z'), ('c.js', 'w'), ('d.js', 'v')]]
    run = dict(units={'a.js::x': dict(id='a.js::x', state='pass', lines=[['src/a.js', 1]])},
               load_errors={'b.js': 'SyntaxError'}, timeouts=['c.js'], crashes={'d.js': 'killed'})
    states = {m['id']: m['state'] for m in classify(expected, run)}
    assert states == {'a.js::x': 'pass', 'a.js::y': 'fail', 'b.js::z': 'compile-fail', 'c.js::w': 'timeout', 'd.js::v': 'error'}


def test_classify_judges_a_runtime_title_by_every_matching_test():
    from test_survival.js.stages.population import units
    expected = units('a.js', "describe('A', () => {\n  it('adds zero', f);\n"
                     "  for (const n of [1, 2]) { it(`adds ${n}`, f); }\n  for (const m of [3]) { it(`adds ${m}`, f); }\n"
                     "  for (const k of []) { it(`none ${k}`, f); }\n});\n")
    def run(**states):
        return dict(units={i: dict(id=i, file='a.js', titles=i.split('::')[1].split(' > '), state=s,
                                   message='boom' if s != 'pass' else '', lines=[['src/a.js', len(i)]])
                           for i, s in states.items()}, load_errors={}, timeouts=[], crashes={})
    reported = run(**{'a.js::A > adds zero': 'pass', 'a.js::A > adds 1': 'pass', 'a.js::A > adds 2': 'pass', 'a.js::A > adds 3': 'pass'})
    methods = classify(expected, reported)
    # The exact title keeps its own test; two loops with one template share the rest;
    # a loop that reported nothing did not run.
    assert [(m['state'], m.get('instances')) for m in methods] == [('pass', None), ('pass', 3), ('pass', 3), ('fail', 0)]
    assert methods[1]['lines'] == [['src/a.js', 16]]
    reported = run(**{'a.js::A > adds zero': 'pass', 'a.js::A > adds 1': 'pass', 'a.js::A > adds 2': 'error'})
    methods = classify(expected, reported)
    assert (methods[1]['state'], methods[1]['message']) == ('error', 'a.js::A > adds 2: boom')


def test_extraction():
    from test_survival.js.generators.extraction import extract, json_block
    assert extract('x\n###Test START##\n```js\nit(1)\n```\n###Test END##')['code'] == 'it(1)\n'
    assert extract('```javascript\nshort\n```\n```js\nlonger code\n```')['code'] == 'longer code\n'
    assert extract('nothing')['code'] is None
    assert json_block('text ```json\n[{"group": "g", "cases": []}]\n```') == [{'group': 'g', 'cases': []}]


def test_ktester_case_merge_drops_duplicate_inputs():
    from test_survival.js.generators.ktester import TestCases
    cases = TestCases()
    case = {'input': [{'parameter': 'x', 'value': '1'}], 'expected': '1', 'description': 'd'}
    cases.merge([{'group': 'g', 'cases': [case]}])
    cases.merge({'nested': [{'group': 'g', 'cases': [case, {**case, 'input': []}]}]})
    assert [len(g['cases']) for g in cases.to_list()] == [2]


def test_ktester_integration_and_removal():
    pytest.importorskip('tree_sitter_javascript')
    from test_survival.js.generators import jsast
    framework = "const assert = require('assert');\n\ndescribe('f', function () {\n    beforeEach(function () {\n    });\n});\n"
    generated = "const helper = 1;\ndescribe('g', () => {\n  it('a', () => { assert.ok(helper); });\n  it('b', () => {});\n});\n"
    code, added = jsast.insert_tests(framework, generated)
    assert added == ['a', 'b'] and 'const helper = 1;' in code and not jsast.has_error(code)
    assert [t['title'] for t in jsast.tests(code)] == ['a', 'b']
    removed = jsast.remove(code, [(t['start'], t['end']) for t in jsast.tests(code) if t['title'] == 'a'])
    assert [t['title'] for t in jsast.tests(removed)] == ['b']
    assert jsast.signatures('/** doc */\nexport default function f(x) { return x; }') == {'f': '/** doc */\nexport default function f(x)'}


def test_ouedraogo_prompts_name_the_module_and_package():
    from test_survival.js.generators.ouedraogo import render
    for technique in ('ZSL', 'FSL', 'CoT', 'ToT', 'GToT'):
        prompt = render(technique, 'mean', 'SOURCE')
        assert 'SOURCE' in prompt and 'Mocha' in prompt and 'Java ' not in prompt and '{' not in prompt.replace('{\n', '').split('SOURCE')[1][:3]


# End to end -------------------------------------------------------------------
PACKAGE = {'name': 'tiny-stats', 'version': '1.0.0', 'main': 'index.js', 'scripts': {}}
SOURCE_V1 = 'function mean(x) {\n  if (x.length === 0) {\n    throw new Error("empty");\n  }\n  return sum(x) / x.length;\n}\nfunction sum(x) {\n  let s = 0;\n  for (const v of x) s += v;\n  return s;\n}\nmodule.exports = { mean, sum };\n'
SOURCE_V2 = SOURCE_V1.replace('throw new Error("empty");', 'return 0;')
DEV_TEST = 'const assert = require("assert");\nconst stats = require("../index.js");\n\ndescribe("mean", function () {\n  it("averages", function () { assert.strictEqual(stats.mean([1, 3]), 2); });\n  it("rejects empty input", function () { assert.throws(() => stats.mean([])); });\n});\n'
GENERATED = "const assert = require('assert');\nconst tiny_stats = require('tiny-stats');\ndescribe('sum', function () {\n  it('doesn\\'t drop items', function () { assert.strictEqual(tiny_stats.sum([1, 2]), 3); });\n});\n"


def tiny_experiment(tmp_path, monkeypatch, generated, dev_tests=None, rounds=None, groups=('ouedraogo',), test_dir='test',
                    first=None, last=None, **settings):
    """A three-commit package (t, a docs commit, a change of mean) with one stubbed generated file.

    dev_tests replaces the developer test files of t: {file name: content};
    rounds are the round settings of every generator group, groups their names;
    test_dir is the folder of the developer tests; first(repo) adds to the
    commit of t; last(repo) makes the last commit's change in place of the
    change of mean."""
    repo = tmp_path/'repo'
    (repo/'src').mkdir(parents=True)
    (repo/test_dir).mkdir(parents=True)

    def commit(message):
        subprocess.run(['git', '-C', str(repo), 'add', '-A'], check=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', message], check=True)

    subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
    (repo/'package.json').write_text(json.dumps(PACKAGE))
    (repo/'src/stats.js').write_text(SOURCE_V1)
    (repo/'index.js').write_text('module.exports = require("./src/stats.js");\n')
    for name, text in (dev_tests or {'mean.test.js': DEV_TEST}).items():
        (repo/test_dir/name).write_text(text)
    if first:
        first(repo)
    commit('t')
    subprocess.run(['git', '-C', str(repo), 'tag', 'v1'], check=True)
    (repo/'README.md').write_text('docs\n')
    commit('docs only')
    if last:
        last(repo)
    else:
        (repo/'src/stats.js').write_text(SOURCE_V2)
    commit('empty input returns 0')

    exp = tmp_path/'exp'
    exp.mkdir()
    data = {'name': 'tiny', 'project': {'repo': str(repo), 'language': 'javascript', 'build': 'npm'}, 'anchor': 'v1',
            'range': {'branch': 'main', 'skip_untouched': 'main-sources'},
            'javascript': {'dev_runner': 'mocha', 'import_rewrite': {'../index.js': 'tiny-stats'}},
            'scope': {'rule': 'explicit', 'classes': ['src/stats.js']},
            'survival': {'execution': 'batch'}, 'coverage': {'universe': 'production'}, **settings,
            'generators': [{'name': name, 'method': 'ouedraogo', 'impl': 'native', 'params': {'prompts': ['ZSL']},
                            **({'rounds': rounds} if rounds else {})} for name in groups]}
    (exp/'experiment.yaml').write_text(json.dumps(data))
    monkeypatch.setenv('OPENROUTER_API_KEY', 'stub')
    from test_survival import config as cfg, pipeline
    from test_survival.model import openrouter

    def fake_send(self, directory, body, prompt, key):
        text = '###Test START##\n'+generated+'###Test END##'
        (directory/'response.md').write_text(text)
        return dict(status='ok', http_status=200), text

    monkeypatch.setattr(openrouter.OpenRouter, '_send', fake_send)
    return exp, cfg.load(exp), repo, pipeline


@pytest.mark.javascript_integration
def test_javascript_pipeline_end_to_end(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, GENERATED)
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    curve = [r for r in (exp/'results/survival.csv').read_text().splitlines()]
    assert curve[0].startswith('index,sha,date,subject,evaluated,dev_alive')
    last = dict(zip(curve[0].split(','), curve[-1].split(',')))
    assert (last['dev_alive'], last['ouedraogo_alive']) == ('1', '1')
    prompt = (exp/'generated/ouedraogo/round1/prompts/src.stats/ZSL.txt').read_text()
    assert "Import the module itself with `const stats = require('tiny-stats/src/stats');`" in prompt
    assert 'Call the functions through the module: `mean` as `stats.mean`, `sum` as `stats.sum`.' in prompt
    frozen = json.loads((exp/'results/frozen-denominators.json').read_text())
    assert [r['id'] for r in frozen['dev']] == ['mean.test.js::mean > averages', 'mean.test.js::mean > rejects empty input']
    titles = json.loads((exp/'results/runtime-titles.json').read_text())['groups']
    assert (titles['dev']['by_run'], titles['dev']['by_parse'], titles['dev']['differing_files']) == (2, 2, [])
    assert (titles['ouedraogo']['pattern_tests'], titles['ouedraogo']['pattern_instances_at_0']) == (0, 0)
    # The title is counted from the source with its escape decoded, as Mocha reports it.
    assert [r['title'] for r in frozen['ouedraogo']] == ["sum > doesn't drop items"]
    changed = (exp/'results/changed-lines.csv').read_text().splitlines()
    row = dict(zip(changed[0].split(','), changed[-1].split(',')))
    # The changed line (return 0) runs only for empty input: the developer test that
    # now fails executes it; the generated test of sum does not.
    assert (row['all_executable'], row['all_dev_covered'], row['all_dev_covered_passing'], row['all_ouedraogo_covered']) == ('1', '1', '0', '0')
    assert json.loads((exp/'results/builds/1.json').read_text())['build'] == 'skipped-untouched'
    # The last statement of the module (module.exports = ...) runs when the package loads, outside every test: it is
    # a line of both groups, whose test files load the package at their top.
    from test_survival.io import read_csv, read_json
    for group, file in (('dev', 'mean.test.js'), ('ouedraogo', next(iter({r['file'] for r in frozen['ouedraogo']})))):
        assert read_json(exp/f'results/raw/0-{group}.json')['outside'] == [dict(files=[file], lines=[['src/stats.js', 12]])]
        lines = {int(r['line']): (r['covered'], r['covered_passing']) for r in read_csv(exp/f'results/coverage/0-{group}-lines.csv')}
        assert lines[12] == ('yes', 'yes')

    # Saved survival rows are reused only for the same commit, test content and inputs.
    from test_survival.js.stages import survive
    calls = []
    real = survive.run_group

    def counting(adapter, index, group, *args, **kwargs):
        calls.append((index, group))
        return real(adapter, index, group, *args, **kwargs)

    monkeypatch.setattr(survive, 'run_group', counting)
    survive.run(exp, config)
    assert calls == []
    generated = next((exp/'generated/ouedraogo').rglob('*.test.js'))
    generated.write_text(generated.read_text()+'// same ids, new body\n')
    survive.run(exp, config)
    # The anchor (#0) is measured by survive too, so both indices run again.
    assert sorted(calls) == [(0, 'ouedraogo'), (2, 'ouedraogo')]
    calls.clear()
    other = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD~1'], text=True).strip()
    rows = (exp/'results/commits.csv').read_text().splitlines()
    last = rows[-1].split(',')
    (exp/'results/commits.csv').write_text('\n'.join(rows[:-1]+[','.join([last[0], other]+last[2:])])+'\n')
    survive.run(exp, config)
    assert sorted(calls) == [(2, 'dev'), (2, 'ouedraogo')]
    calls.clear()
    # A developer helper file owns no unit but is part of what the tests run.
    (exp/'dev/js-tests-t/helper.js').write_text('module.exports = 1;\n')
    survive.run(exp, config)
    assert sorted(calls) == [(0, 'dev'), (2, 'dev')]



EXPORTS_DEV_TEST = """const assert = require('assert');
const stats = require('../index.js');
module.exports = { mean: {
  averages: () => assert.strictEqual(stats.mean([1, 3]), 2),
  'rejects empty input': () => assert.throws(() => stats.mean([])),
} };
"""


@pytest.mark.javascript_integration
def test_exports_tests_are_counted_once_after_a_file_that_fails_to_load(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    # a.test.js is loaded first and throws. The interface bound again after it
    # must not leave a second listener that registers the next file's tests twice.
    exp, config, repo, pipeline = tiny_experiment(
        tmp_path, monkeypatch, GENERATED,
        dev_tests={'a.test.js': "throw new Error('does not load');\n", 'mean.test.js': EXPORTS_DEV_TEST},
        javascript={'dev_runner': 'mocha', 'dev_mocha_ui': 'exports', 'import_rewrite': {'../index.js': 'tiny-stats'}})
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    at_t = json.loads((exp/'results/dev-at-t.json').read_text())
    assert list(at_t['load_errors']) == ['a.test.js'] and at_t['observed'] == 2
    frozen = json.loads((exp/'results/frozen-denominators.json').read_text())
    assert [r['id'] for r in frozen['dev']] == ['mean.test.js::mean > averages', 'mean.test.js::mean > rejects empty input']
    curve = (exp/'results/survival.csv').read_text().splitlines()
    rows = [dict(zip(curve[0].split(','), line.split(','))) for line in curve[1:]]
    # Both tests pass at t; the change of mean breaks the second one.
    assert [(r['dev_alive'], r['dev_broken']) for r in rows if r['evaluated'] == 'yes'] == [('2', '0'), ('1', '1')]


@pytest.mark.javascript_integration
def test_a_dev_matched_stop_is_decided_again_when_scope_finds_more_developer_tests(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.io import read_json, write_json
    from test_survival.js.stages import scope
    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, GENERATED, rounds={'max': 3, 'until_dev_matched': True})
    # A finished experiment whose scope found one of the two developer tests, as
    # a scope did while node-tap files shared a process. Each round generates one
    # test, so generation stopped after round 1.
    found = scope.developer_units
    monkeypatch.setattr(scope, 'developer_units', lambda *arguments: found(*arguments)[:1])
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    first = read_json(exp/'generated/ouedraogo/rounds.json')
    assert ([r['directory'] for r in first['rounds']], first['stopped']) == (['round1'], 'dev-matched')
    response = next((exp/'generated/ouedraogo/round1').rglob('response.md'))
    written = response.stat().st_mtime_ns
    # Scope is repeated and finds both. The group's fingerprint is unchanged, so
    # round 1 is kept, but one test no longer matches two developer tests.
    monkeypatch.setattr(scope, 'developer_units', found)
    write_json(exp/'state/scope.json', dict(read_json(exp/'state/scope.json'), config_hash='another identity'))
    assert pipeline.run(exp, config, no_panel=True, no_progress=True) == ['scope', 'generate', 'survive', 'cover', 'report']
    second = read_json(exp/'generated/ouedraogo/rounds.json')
    assert ([r['directory'] for r in second['rounds']], second['stopped']) == (['round1', 'round2'], 'dev-matched')
    assert second['rounds'][0] == first['rounds'][0] and second['config_hash'] == first['config_hash']
    assert response.stat().st_mtime_ns == written
    frozen = read_json(exp/'results/frozen-denominators.json')
    assert (len(frozen['dev']), len(frozen['ouedraogo'])) == (2, 2)
    curve = (exp/'results/survival.csv').read_text().splitlines()
    assert dict(zip(curve[0].split(','), curve[-1].split(',')))['ouedraogo_alive'] == '2'
    # Decided again against the same number of developer tests, the stop holds.
    write_json(exp/'state/generate.json', dict(read_json(exp/'state/generate.json'), config_hash='another identity'))
    assert pipeline.run(exp, config, no_panel=True, no_progress=True) == ['generate', 'survive', 'cover', 'report']
    assert read_json(exp/'generated/ouedraogo/rounds.json') == second


@pytest.mark.javascript_integration
def test_a_group_only_run_leaves_another_group_whose_dev_matched_stop_no_longer_holds_unfinished(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.io import read_json, write_json
    from test_survival.js.stages import scope
    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, GENERATED, groups=('ouedraogo', 'other'),
                                                  rounds={'max': 3, 'until_dev_matched': True})

    def rounds(name):
        record = read_json(exp/'generated'/name/'rounds.json')
        return [r['directory'] for r in record['rounds']], record['stopped']

    def responses(name):
        return {str(f.relative_to(exp)): f.stat().st_mtime_ns for f in (exp/'generated'/name).rglob('response.md')}

    # As in the test above: a finished experiment whose scope found one of the
    # two developer tests, then a scope that finds both.
    found = scope.developer_units
    monkeypatch.setattr(scope, 'developer_units', lambda *arguments: found(*arguments)[:1])
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    assert rounds('ouedraogo') == rounds('other') == (['round1'], 'dev-matched')
    first = {name: responses(name) for name in ('ouedraogo', 'other')}
    frozen = (exp/'results/frozen-denominators.json').read_bytes()
    monkeypatch.setattr(scope, 'developer_units', found)
    write_json(exp/'state/scope.json', dict(read_json(exp/'state/scope.json'), config_hash='another identity'))
    assert pipeline.run(exp, config, until='scope', no_panel=True, no_progress=True) == ['scope']
    # Generating for one group continues that group only. The other group is
    # not generated for, but its one test no longer matches two developer tests:
    # the populations are not fixed and generate is not completed.
    assert pipeline.run(exp, config, stage='generate', group='ouedraogo', no_panel=True, no_progress=True) == ['generate']
    assert rounds('ouedraogo') == (['round1', 'round2'], 'dev-matched')
    assert rounds('other') == (['round1'], 'dev-matched') and responses('other') == first['other']
    state = read_json(exp/'state/generate.json')
    assert state['status'] == 'pending' and list(state['group_hashes']) == ['ouedraogo']
    assert 'not yet: other' in state['notes']
    assert (exp/'results/frozen-denominators.json').read_bytes() == frozen
    # The next run continues the other group; the first group makes no model call.
    selective = responses('ouedraogo')
    assert pipeline.run(exp, config, no_panel=True, no_progress=True) == ['generate', 'survive', 'cover', 'report']
    assert rounds('other') == (['round1', 'round2'], 'dev-matched')
    assert responses('ouedraogo') == selective
    assert first['other'].items() <= responses('other').items()
    assert {name: len(tests) for name, tests in read_json(exp/'results/frozen-denominators.json').items()} == {'dev': 2, 'ouedraogo': 2, 'other': 2}
    curve = (exp/'results/survival.csv').read_text().splitlines()
    last = dict(zip(curve[0].split(','), curve[-1].split(',')))
    assert (last['ouedraogo_alive'], last['other_alive']) == ('2', '2')
    state = read_json(exp/'state/generate.json')
    assert state['status'] == 'completed' and sorted(state['group_hashes']) == ['other', 'ouedraogo']


def test_a_scope_completed_before_tap_files_ran_alone_is_repeated(tmp_path):
    from test_survival.config import STAGES, TAP_RULE, canonical_hash, stage_hash, stage_inputs
    from test_survival.io import read_json, write_json
    from test_survival.pipeline import PipelineError, run
    exp = tmp_path/'exp'
    tap = validate(javascript(project={'repo': str(exp), 'language': 'javascript', 'build': 'npm'}))
    mocha = validate(javascript(project={'repo': str(exp), 'language': 'javascript', 'build': 'npm'}, javascript={'dev_runner': 'mocha'}))
    # The rule is part of scope and of every stage that reads the frozen
    # developer tests, not of prepare or of what a generator group generated.
    assert {stage for stage in STAGES if stage_inputs(tap, stage).get('tap_rule') == TAP_RULE} == set(STAGES)-{'prepare'}
    assert 'tap_rule' not in stage_inputs(validate(javascript(generators=[{'name': 'o', 'method': 'ouedraogo', 'impl': 'native'}])),
                                          'generate', 'o')
    assert not any('tap_rule' in stage_inputs(mocha, stage) for stage in STAGES)
    assert not any('tap_rule' in stage_inputs(validate({'name': 'j', 'anchor': 't', 'project': {'repo': str(exp)}}), stage) for stage in STAGES)

    calls = []
    handlers = {stage: (lambda exp, config, stage=stage: calls.append(stage) or 'done') for stage in ('prepare', 'scope')}
    assert run(exp, tap, until='scope', handlers=handlers, no_panel=True) == ['prepare', 'scope']
    # The state such a scope left: completed, under the identity without the rule.
    before = canonical_hash({k: v for k, v in stage_inputs(tap, 'scope').items() if k != 'tap_rule'})
    assert before != stage_hash(tap, 'scope')
    write_json(exp/'state/scope.json', dict(read_json(exp/'state/scope.json'), config_hash=before))
    with pytest.raises(PipelineError, match='generate requires completed, current stage scope'):
        run(exp, tap, stage='generate', handlers=handlers, no_panel=True)
    calls.clear()
    assert run(exp, tap, until='scope', handlers=handlers, no_panel=True) == ['scope']
    assert calls == ['scope'] and read_json(exp/'state/scope.json')['config_hash'] == stage_hash(tap, 'scope')


def test_the_mocha_run_rule_is_part_of_the_stages_that_read_mocha_results(tmp_path):
    from test_survival.config import MOCHA_RULE, STAGES, stage_inputs
    exp = tmp_path/'exp'
    project = {'repo': str(exp), 'language': 'javascript', 'build': 'npm'}
    group = [{'name': 'o', 'method': 'ouedraogo', 'impl': 'native'}]

    def stages(config, name=None):
        return {stage for stage in STAGES if stage_inputs(config, stage, name if stage == 'generate' else None).get('mocha_rule') == MOCHA_RULE}

    # Mocha developer tests: scope and every stage that reads what it froze.
    mocha = validate(javascript(project=project, javascript={'dev_runner': 'mocha'}, generators=group))
    assert stages(mocha) == set(STAGES)-{'prepare'}
    assert stages(validate(javascript(project=project, javascript={'dev_runner': 'mocha'}))) == set(STAGES)-{'prepare'}
    # node-tap developer tests: generated tests are Mocha tests, measured from survive on.
    assert stages(validate(javascript(project=project, generators=group))) == {'survive', 'cover', 'report'}
    assert stages(validate(javascript(project=project))) == set()
    # Never of what a generator group generated, nor of a Java experiment.
    assert 'generate' not in stages(mocha, 'o')
    assert not any('mocha_rule' in stage_inputs(validate({'name': 'j', 'anchor': 't', 'project': {'repo': str(exp)}}), stage) for stage in STAGES)


LATE = ("describe('late', function () {\n  it('first', function () {});\n"
        "  it('throws late', function () { setImmediate(() => { throw new Error('too late'); }); });\n});\n")
# The first test executes the line the last commit changes, the second does not.
AFTER = ("const assert = require('assert');\nconst stats = require(%s);\ndescribe('after', function () {\n"
         "  it('tolerates nothing', function () { try { stats.mean([]); } catch (error) {} });\n"
         "  it('adds', function () { assert.strictEqual(stats.sum([1, 2]), 3); });\n});\n")


@pytest.mark.javascript_integration
@pytest.mark.parametrize('stopped_after', ['report', 'generate'])
def test_results_from_before_a_given_up_mocha_run_ran_files_alone_are_replaced(tmp_path, monkeypatch, stopped_after):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival import config as cfg
    from test_survival.config import STAGES, canonical_hash, stage_inputs
    from test_survival.io import read_json, write_json
    from test_survival.js import adapter
    from test_survival.model import openrouter
    # The harness as it was: a run Mocha gave up counted as complete.
    current = adapter.RUNTIME
    former = tmp_path/'former-runtime'
    shutil.copytree(current, former, ignore=shutil.ignore_patterns('node_modules'))
    text = (former/'harness.js').read_text()
    marked = 'runner.abort = function () { givenUp = true;'
    assert marked in text
    (former/'harness.js').write_text(text.replace(marked, 'runner.abort = function () {'))

    def experiment(name):
        (tmp_path/name).mkdir()
        exp, config, repo, pipeline = tiny_experiment(
            tmp_path/name, monkeypatch, '', dev_tests={'a.test.js': LATE, 'b.test.js': AFTER % '"../index.js"'})
        # Two generated files in the group: the first throws late as well.
        data = json.loads((exp/'experiment.yaml').read_text())
        data['generators'][0]['params']['prompts'] = ['CoT', 'ZSL']
        (exp/'experiment.yaml').write_text(json.dumps(data))

        def fake_send(self, directory, body, prompt, key):
            late = 'CoT' in directory.parts
            text = '###Test START##\n'+(LATE if late else AFTER % "'tiny-stats'")+'###Test END##'
            (directory/'response.md').write_text(text)
            return dict(status='ok', http_status=200), text

        monkeypatch.setattr(openrouter.OpenRouter, '_send', fake_send)
        return exp, cfg.load(exp), pipeline

    def results(exp):
        frozen = read_json(exp/'results/frozen-denominators.json')
        # Every table of the report, without what names the commits of that repository.
        tables = {f.name: [{k: v for k, v in row.items() if k not in ('sha', 'date')} for row in csv.DictReader(f.open())]
                  for f in sorted((exp/'results').glob('*.csv'))}
        return {name: sorted(r['id'] for r in rows) for name, rows in frozen.items()}, tables

    exp, config, pipeline = experiment('clean')
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    clean = results(exp)
    assert {name: len(ids) for name, ids in clean[0].items()} == {'dev': 4, 'ouedraogo': 4}
    last = clean[1]['survival.csv'][-1]
    assert (last['dev_alive'], last['ouedraogo_alive']) == ('3', '3')

    exp, config, pipeline = experiment('resumed')
    monkeypatch.setattr(adapter, 'RUNTIME', former)
    assert pipeline.run(exp, config, until=stopped_after, no_panel=True, no_progress=True)[-1] == stopped_after
    monkeypatch.setattr(adapter, 'RUNTIME', current)
    # The state that run left: its stages completed under the identities without the rule.
    for stage in STAGES[:STAGES.index(stopped_after)+1]:
        state = read_json(exp/'state'/f'{stage}.json')
        before = canonical_hash({k: v for k, v in stage_inputs(config, stage).items() if k != 'mocha_rule'})
        write_json(exp/'state'/f'{stage}.json', dict(state, config_hash=before))
    if stopped_after == 'report':
        assert results(exp) != clean
    responses = {str(f.relative_to(exp)): f.stat().st_mtime_ns for f in (exp/'generated').rglob('response.md')}
    assert len(responses) == 2
    assert pipeline.run(exp, config, no_panel=True, no_progress=True) == ['scope', 'generate', 'survive', 'cover', 'report']
    assert results(exp) == clean
    assert {str(f.relative_to(exp)): f.stat().st_mtime_ns for f in (exp/'generated').rglob('response.md')} == responses


# All three tests pass at t, where mean([]) throws. After the change mean([])
# returns 0: the first test executes the changed line, the second never ends,
# and the third is never reached.
STALLING = """const tiny_stats = require('tiny-stats');
describe('mean of nothing', function () {
  it('is tolerated', function () { try { tiny_stats.mean([]); } catch (error) {} });
  it('is retried', function () { try { while (tiny_stats.mean([]) === 0) {} } catch (error) {} });
  it('comes last', function () {});
});
"""


@pytest.mark.javascript_integration
def test_lines_lost_with_a_stopped_run_are_unmeasured(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.io import read_csv, read_json
    from test_survival.js import adapter as module
    monkeypatch.setattr(module, 'STALL_GRACE', 2)
    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, STALLING,
                                                  runner={'timeouts': {'build': 600, 'compile': 300, 'test_class': 1}})
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    curve = read_csv(exp/'results/survival.csv')
    assert [r['ouedraogo_alive'] for r in curve if r['evaluated'] == 'yes'] == ['3', '0']
    raw = read_json(exp/'results/raw/2-ouedraogo.json')
    assert [(m['state'], 'lines' in m) for m in raw['methods']] == [('timeout', False)]*3
    # The stopped process took the lines of all three tests with it, also those
    # of the test that executed the changed line. None of them is a measured
    # zero: no pair, and each break is unmeasured.
    assert not [r for r in read_csv(exp/'results/per-test-changed-lines.csv') if r['group'] == 'ouedraogo']
    commits = {r['group']: r for r in read_csv(exp/'results/per-test-changed-lines-commits.csv')}
    assert (commits['ouedraogo']['executed'], commits['ouedraogo']['union_covered']) == ('0', '0')
    assert commits['dev']['executed'] == '2'
    tests = [r for r in read_csv(exp/'results/per-test-changed-lines-tests.csv') if r['group'] == 'ouedraogo']
    assert [(r['commits_executed'], r['broke_touching'], r['broke_not_touching'], r['broke_unmeasured']) for r in tests] == [('0', '0', '0', '1')]*3
    changed = read_csv(exp/'results/changed-lines.csv')[-1]
    assert (changed['all_executable'], changed['all_ouedraogo_covered']) == ('1', '0')


@pytest.mark.parametrize('build', [None, 'pnpm'])
def test_init_writes_javascript_template(tmp_path, build):
    import yaml
    from test_survival.cli import main
    arguments = ['init', str(tmp_path), '--language', 'javascript'] + (['--build', build] if build else [])
    assert main(arguments) == 0
    config = validate(yaml.safe_load((tmp_path/'experiment.yaml').read_text()))
    assert config['project']['language'] == 'javascript'
    assert config['project']['build'] == (build or 'auto')
    assert {g['name']: g['impl'] for g in config['generators']} == dict(ouedraogo='native', ktester='native', testpilot='author-tool')
    assert main(['init', str(tmp_path/'other'), '--language', 'javascript', '--build', 'maven']) == 2


def test_relocatable_install_links(tmp_path):
    from test_survival.js.adapter import relocatable
    root = tmp_path/'checkout'
    modules = root/'node_modules'
    (modules/'.pnpm/pkg@1/node_modules/pkg').mkdir(parents=True)
    (modules/'pkg').symlink_to('.pnpm/pkg@1/node_modules/pkg', target_is_directory=True)
    (root/'vendor/local').mkdir(parents=True)
    assert relocatable(modules, root)
    (modules/'outside').symlink_to(tmp_path, target_is_directory=True)
    assert relocatable(modules, root)
    (modules/'local').symlink_to('../vendor/local', target_is_directory=True)
    assert not relocatable(modules, root)
    (modules/'local').unlink()
    (modules/'absolute').symlink_to(modules/'pkg', target_is_directory=True)
    assert not relocatable(modules, root)


@pytest.mark.javascript_integration
def test_install_keeps_checkout_local_dependencies_in_the_checkout(tmp_path):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.js.adapter import JavaScriptAdapter
    repo = tmp_path/'repo'
    (repo/'vendor/sample').mkdir(parents=True)
    (repo/'vendor/sample/package.json').write_text(json.dumps({'name': 'sample-local-fixture', 'version': '1.0.0', 'main': 'index.js'}))
    (repo/'vendor/sample/index.js').write_text('module.exports = 42;\n')
    (repo/'package.json').write_text(json.dumps({'name': 'host', 'version': '1.0.0',
                                                  'dependencies': {'sample-local-fixture': 'file:vendor/sample'}}))
    subprocess.run(['npm', 'install', '--package-lock-only', '--offline', '--no-audit', '--no-fund'], cwd=repo, check=True,
                   capture_output=True)
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
    subprocess.run(['git', '-C', str(repo), 'add', '-A'], check=True)
    subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 't'], check=True)
    sha = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
    config = validate(javascript(project={'repo': str(repo), 'language': 'javascript', 'build': 'npm'}))
    adapter = JavaScriptAdapter(tmp_path/'exp', config)
    for index in (1, 2):
        root = adapter.checkout(index, sha)
        result = adapter.install(index, root)
        assert result['exit_code'] == 0 and result.get('shared') is False
        assert not (root/'node_modules').is_symlink()
        out = subprocess.run(['node', '-e', 'console.log(require("sample-local-fixture"))'], cwd=root, capture_output=True, text=True)
        assert out.stdout.strip() == '42', out.stderr
    assert not (tmp_path/'exp/work/js/node-modules').exists() or not any((tmp_path/'exp/work/js/node-modules').iterdir())


@pytest.mark.javascript_integration
def test_install_keeps_sibling_package_links_of_a_nested_module(tmp_path):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.js.adapter import JavaScriptAdapter
    repo = tmp_path/'repo'
    (repo/'packages/shared').mkdir(parents=True)
    (repo/'packages/app').mkdir()
    (repo/'packages/shared/package.json').write_text(json.dumps({'name': 'shared', 'version': '1.0.0', 'main': 'index.js'}))
    (repo/'packages/shared/index.js').write_text('module.exports = 42;\n')
    (repo/'packages/app/package.json').write_text(json.dumps({'name': 'app', 'version': '1.0.0',
                                                               'dependencies': {'shared': 'file:../shared'}}))
    subprocess.run(['npm', 'install', '--package-lock-only', '--offline', '--no-audit', '--no-fund'], cwd=repo/'packages/app',
                   check=True, capture_output=True)
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
    subprocess.run(['git', '-C', str(repo), 'add', '-A'], check=True)
    subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 't'], check=True)
    sha = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
    config = validate(javascript(project={'repo': str(repo), 'language': 'javascript', 'build': 'npm', 'module': 'packages/app'}))
    adapter = JavaScriptAdapter(tmp_path/'exp', config)
    root = adapter.checkout(1, sha)
    result = adapter.install(1, root)
    assert result['exit_code'] == 0 and result.get('shared') is False
    out = subprocess.run(['node', '-e', 'console.log(require("shared"))'], cwd=root, capture_output=True, text=True)
    assert out.stdout.strip() == '42', out.stderr


COUNTED = """for (const n of []) { it(`case ${n}`, () => {}); }
describe('case suite', () => { for (const n of [1]) { it(`ok ${n}`, () => {}); } });
describe('A', () => {
  it(/* a note */ 'literal', () => {});
  it('pending' /* later */);
  for (const n of ['a', 'b\\nc']) { it(`multi ${n}`, () => { if (n !== 'a') throw new Error('two'); }); }
  for (const n of [1, 2]) { it(`adds ${n}`, () => { if (n === 2) throw new Error('two'); }); }
  it.skip('skipped', () => {});
  xit('crossed', () => {});
  it('pending');
  describe.skip('S', () => { it('in a skipped suite', () => {}); });
  xdescribe('X', () => { it('in a crossed suite', () => {}); });
});
"""


@pytest.mark.javascript_integration
def test_parsed_tests_match_what_mocha_reports(tmp_path):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.stages.population import units
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    adapter = JavaScriptAdapter(tmp_path/'exp', config)
    base = adapter.root(1)
    base.mkdir(parents=True)
    (base/'a.test.js').write_text(COUNTED)
    run = adapter.run_tests(1, 'count', 'mocha', base, [base/'a.test.js'], [], coverage=False)
    assert sorted(run['units']) == ['a.test.js::A > adds 1', 'a.test.js::A > adds 2', 'a.test.js::A > literal',
                                    'a.test.js::A > multi a', 'a.test.js::A > multi b\nc', 'a.test.js::case suite > ok 1']
    expected = units('a.test.js', COUNTED)
    # A substitution matches a line break, and never reaches across suites:
    # the empty top-level loop did not run although `case suite > ok 1` did.
    assert [(m['id'], m['state'], m.get('instances')) for m in classify(expected, run)] == [
        ('a.test.js::case ${n}', 'fail', 0), ('a.test.js::case suite > ok ${n}', 'pass', 1),
        ('a.test.js::A > literal', 'pass', None), ('a.test.js::A > multi ${n}', 'fail', 2),
        ('a.test.js::A > adds ${n}', 'fail', 2)]


@pytest.mark.javascript_integration
def test_a_run_that_mocha_gives_up_runs_files_alone(tmp_path):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.js.adapter import JavaScriptAdapter
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    adapter = JavaScriptAdapter(tmp_path/'exp', config)
    base = adapter.root(1)
    base.mkdir(parents=True)
    # A callback the test left behind throws once the test has passed: Mocha fails the test and ends the whole run.
    (base/'a.test.js').write_text("describe('a', () => {\n  it('first', () => {});\n"
                                  "  it('throws late', () => { setImmediate(() => { throw new Error('too late'); }); });\n"
                                  "  it('after', () => {});\n});\n")
    (base/'b.test.js').write_text("describe('b', () => { it('passes', () => {}); });\n")
    run = adapter.run_tests(1, 'late', 'mocha', base, [base/'a.test.js', base/'b.test.js'], [], coverage=False)
    # The tests of the file after it are run; the file that did it is reported, with the error.
    assert {i: u['state'] for i, u in run['units'].items()} == {
        'a.test.js::a > first': 'pass', 'a.test.js::a > throws late': 'fail', 'b.test.js::b > passes': 'pass'}
    assert list(run['crashes']) == ['a.test.js'] and 'too late' in run['crashes']['a.test.js']
    rows = [dict(id=f'a.test.js::a > {t}', file='a.test.js') for t in ('first', 'throws late', 'after')]
    rows.append(dict(id='b.test.js::b > passes', file='b.test.js'))
    assert [m['state'] for m in classify(rows, run)] == ['pass', 'fail', 'error', 'pass']


@pytest.mark.javascript_integration
def test_premature_exit_runs_files_alone(tmp_path):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.js.adapter import JavaScriptAdapter
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    adapter = JavaScriptAdapter(tmp_path/'exp', config)
    base = adapter.root(1)
    base.mkdir(parents=True)
    (base/'a.test.js').write_text("describe('a', () => { it('exits', () => { process.exit(7); }); });\n")
    (base/'b.test.js').write_text("describe('b', () => { it('passes', () => {}); });\n")
    # Every file is in the checkout before the first run: a run leaves the checkout as it found it.
    (base/'c.test.js').write_text("describe('s', () => { afterEach(() => process.exit(7)); it('x', () => {}); });\n")
    (base/'d.test.js').write_text("describe('s', () => { after(() => process.exit(7)); it('y', () => {}); });\n")
    run = adapter.run_tests(1, 'check', 'mocha', base, [base/'a.test.js', base/'b.test.js'], [], coverage=False)
    assert list(run['crashes']) == ['a.test.js']
    assert {i: u['state'] for i, u in run['units'].items()} == {'b.test.js::b > passes': 'pass'}
    # A test whose teardown exits early has not passed.
    files = [base/'c.test.js', base/'d.test.js', base/'b.test.js']
    run = adapter.run_tests(1, 'teardown', 'mocha', base, files, [], coverage=False)
    assert sorted(run['crashes']) == ['c.test.js', 'd.test.js']
    assert {i: u['state'] for i, u in run['units'].items()} == {'b.test.js::b > passes': 'pass'}
    rows = [dict(id='c.test.js::s > x', file='c.test.js'), dict(id='d.test.js::s > y', file='d.test.js'),
            dict(id='b.test.js::b > passes', file='b.test.js')]
    assert [m['state'] for m in classify(rows, run)] != ['pass', 'pass', 'pass']
    assert classify(rows, run)[2]['state'] == 'pass'


def test_tap_files_run_alone_and_mocha_files_together(tmp_path, monkeypatch):
    from test_survival.js.adapter import JavaScriptAdapter
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    adapter = JavaScriptAdapter(tmp_path/'exp', config)
    base = tmp_path/'tests'
    files = [base/'a.test.js', base/'b.test.js']
    calls = []

    def harness(index, folder, runner, base, files, production, coverage, ui='bdd', test_timeout=None):
        calls.append((folder.name, [f.name for f in files], ui))
        unit = f'{files[0].name}::runs'
        return dict(units=[dict(id=unit, file=files[0].name, state='pass')], load_errors={}, done=True, exit=0, excerpt='',
                    files=[f.name for f in files], outside=None, ended=[])

    monkeypatch.setattr(adapter, '_harness', harness)
    run = adapter.run_tests(1, 'tap', 'tap', base, files, [], coverage=False)
    # A tap file is one root test, so it never shares a process with another file.
    assert calls == [('file-0', ['a.test.js'], 'bdd'), ('file-1', ['b.test.js'], 'bdd')]
    assert sorted(run['units']) == ['a.test.js::runs', 'b.test.js::runs'] and not run['crashes'] and not run['timeouts']
    calls.clear()
    adapter.run_tests(1, 'mocha', 'mocha', base, files, [], coverage=False, ui='exports')
    assert calls == [('all', ['a.test.js', 'b.test.js'], 'exports')]
    # Generated Mocha files are asked to run alone as well.
    calls.clear()
    adapter.run_tests(1, 'generated', 'mocha', base, files, [], coverage=False, alone=True)
    assert calls == [('file-0', ['a.test.js'], 'bdd'), ('file-1', ['b.test.js'], 'bdd')]


# A test that replaces a function of the package and never puts it back, and a
# test that needs that function: together in one process the second fails.
REPLACING = "const stats = require(%s);\ndescribe('replaces', function () {\n  it('sum', function () { stats.sum = function () { return 0; }; });\n});\n"
NEEDING = ("const assert = require('assert');\nconst stats = require(%s);\ndescribe('needs', function () {\n"
           "  it('sum', function () { assert.strictEqual(stats.sum([1, 2]), 3); });\n});\n")


@pytest.mark.javascript_integration
def test_generated_files_run_alone_and_developer_mocha_files_together(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival import config as cfg
    from test_survival.config import GENERATED_RULE, STAGES, canonical_hash, stage_hash, stage_inputs
    from test_survival.io import read_json, write_json
    from test_survival.js import common
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.model import openrouter
    project = {'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}
    group = [{'name': 'o', 'method': 'ouedraogo', 'impl': 'native'}]

    def stages(config):
        return {stage for stage in STAGES if stage_inputs(config, stage).get('generated_rule') == GENERATED_RULE}

    # Part of survive and the stages after it wherever generated tests are measured, whatever runs the developer tests.
    assert stages(validate(javascript(project=project, generators=group))) == {'survive', 'cover', 'report'}
    assert stages(validate(javascript(project=project, javascript={'dev_runner': 'mocha'}, generators=group))) == {'survive', 'cover', 'report'}
    assert stages(validate(javascript(project=project, javascript={'dev_runner': 'mocha'}))) == set()
    assert not any('generated_rule' in stage_inputs(validate({'name': 'j', 'anchor': 't', 'project': {'repo': str(tmp_path)}}), stage) for stage in STAGES)

    exp, config, repo, pipeline = tiny_experiment(
        tmp_path, monkeypatch, '', dev_tests={'a.test.js': REPLACING % '"../index.js"', 'b.test.js': NEEDING % '"../index.js"'})
    data = json.loads((exp/'experiment.yaml').read_text())
    data['generators'][0]['params']['prompts'] = ['CoT', 'ZSL']
    (exp/'experiment.yaml').write_text(json.dumps(data))
    config = cfg.load(exp)

    def fake_send(self, directory, body, prompt, key):
        text = '###Test START##\n'+(REPLACING if 'CoT' in directory.parts else NEEDING) % "'tiny-stats'"+'###Test END##'
        (directory/'response.md').write_text(text)
        return dict(status='ok', http_status=200), text

    monkeypatch.setattr(openrouter.OpenRouter, '_send', fake_send)

    def alive(exp):
        with (exp/'results/survival.csv').open() as stream:
            last = list(csv.DictReader(stream))[-1]
        return last['dev_alive'], last['ouedraogo_alive']

    # An experiment measured while the generated files of a group shared a process.
    run_tests = JavaScriptAdapter.run_tests
    monkeypatch.setattr(JavaScriptAdapter, 'run_tests', lambda self, *a, **k: run_tests(self, *a, **dict(k, alone=False)))
    monkeypatch.setattr(common, 'GENERATED_RULE', 'shared-process')
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    assert alive(exp) == ('1', '1')
    for stage in ('survive', 'cover', 'report'):
        before = canonical_hash({k: v for k, v in stage_inputs(config, stage).items() if k != 'generated_rule'})
        assert before != stage_hash(config, stage)
        write_json(exp/'state'/f'{stage}.json', dict(read_json(exp/'state'/f'{stage}.json'), config_hash=before))
    monkeypatch.setattr(JavaScriptAdapter, 'run_tests', run_tests)
    monkeypatch.setattr(common, 'GENERATED_RULE', GENERATED_RULE)
    responses = {str(f.relative_to(exp)): f.stat().st_mtime_ns for f in (exp/'generated').rglob('response.md')}
    def measured():
        # Rows of commits that were measured (a skipped commit's row is written by every run).
        return {f.name: f.stat().st_mtime_ns for f in (exp/'results/raw').glob('*-dev.json*')
                if read_json(f.with_name(f.name.removesuffix('.gz')))['status'] == 'evaluated'}

    developer = measured()
    assert len(developer) == 2
    # It is measured again from survive. Generated files now run alone, so the
    # test that needs the function passes; the developer files still share a
    # process, as the project's own command runs them, and are not measured again.
    assert pipeline.run(exp, config, no_panel=True, no_progress=True) == ['survive', 'cover', 'report']
    assert alive(exp) == ('1', '2')
    assert {str(f.relative_to(exp)): f.stat().st_mtime_ns for f in (exp/'generated').rglob('response.md')} == responses
    assert measured() == developer
    assert pipeline.run(exp, config, no_panel=True, no_progress=True) == []


TAP_ROOT_PLAN = """const t = require('tap');
t.plan(1);
t.test('planned', (t) => { t.ok(true); t.end(); });
"""
TAP_PLAIN = """const t = require('tap');
t.test('first', (t) => { t.ok(true); t.end(); });
t.test('second', (t) => { t.equal(1, 2); t.end(); });
"""


@pytest.mark.javascript_integration
def test_tap_root_plan_of_one_file_does_not_end_the_next_file(tmp_path):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.js.adapter import JavaScriptAdapter
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    adapter = JavaScriptAdapter(tmp_path/'exp', config)
    base = adapter.root(1)
    base.mkdir(parents=True)
    (base/'package.json').write_text(json.dumps(dict(name='tap-files', version='1.0.0', devDependencies={'tap': '16.3.10'})))
    subprocess.run(['npm', 'install', '--no-audit', '--no-fund', '--ignore-scripts'], cwd=base, check=True, timeout=300,
                   capture_output=True)
    (base/'a.test.js').write_text(TAP_ROOT_PLAN)
    (base/'b.test.js').write_text(TAP_PLAIN)
    run = adapter.run_tests(1, 'check', 'tap', base, [base/'a.test.js', base/'b.test.js'], [], coverage=False)
    # In one process the plan of a.test.js ends the root test before b.test.js
    # adds its tests, and they are dropped without an error.
    assert {i: u['state'] for i, u in run['units'].items()} == {
        'a.test.js::planned': 'pass', 'b.test.js::first': 'pass', 'b.test.js::second': 'fail'}
    assert not run['load_errors'] and not run['crashes'] and not run['timeouts']


MOCHA_EXPORTS = """const assert = require('assert');
module.exports = { numbers: { adds: () => assert.strictEqual(1 + 1, 2), fails: () => assert.strictEqual(1, 2) } };
"""
MOCHA_TDD = """const assert = require('assert');
suite('numbers', () => { test('adds', () => assert.strictEqual(1 + 1, 2)); });
"""


@pytest.mark.javascript_integration
def test_mocha_interface_of_the_developer_tests(tmp_path):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.js.adapter import JavaScriptAdapter
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    adapter = JavaScriptAdapter(tmp_path/'exp', config)
    base = adapter.root(1)
    base.mkdir(parents=True)
    (base/'e.test.js').write_text(MOCHA_EXPORTS)
    (base/'t.test.js').write_text(MOCHA_TDD)
    run = adapter.run_tests(1, 'exports', 'mocha', base, [base/'e.test.js'], [], coverage=False, ui='exports')
    assert {i: u['state'] for i, u in run['units'].items()} == {
        'e.test.js::numbers > adds': 'pass', 'e.test.js::numbers > fails': 'fail'}
    run = adapter.run_tests(1, 'tdd', 'mocha', base, [base/'t.test.js'], [], coverage=False, ui='tdd')
    assert {i: u['state'] for i, u in run['units'].items()} == {'t.test.js::numbers > adds': 'pass'}
    # Under the default interface neither file gives a test: `suite` is not
    # defined, and exported functions are not tests.
    run = adapter.run_tests(1, 'bdd', 'mocha', base, [base/'e.test.js', base/'t.test.js'], [], coverage=False)
    assert not run['units'] and list(run['load_errors']) == ['t.test.js']


@pytest.mark.javascript_integration
def test_endless_test_is_stopped_before_the_limit_of_the_run(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.js import adapter as module
    monkeypatch.setattr(module, 'STALL_GRACE', 2)
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'},
                                 runner={'timeouts': {'build': 600, 'compile': 300, 'test_class': 1}}))
    adapter = module.JavaScriptAdapter(tmp_path/'exp', config)
    base = adapter.root(1)
    base.mkdir(parents=True)
    # a.test.js registers a hook on the root suite, which reaches b.test.js only
    # when the two files run in one process.
    (base/'a.test.js').write_text("beforeEach(function () { this.value = 42; });\ndescribe('a', () => { it('passes', () => {}); });\n")
    (base/'b.test.js').write_text("describe('b', () => { it('reads', function () { if (this.value !== 42) throw new Error('no value'); }); });\n")
    (base/'c.test.js').write_text("describe('c', () => { it('ok', () => {}); it('loops', () => { for (;;) {} }); });\n")
    (base/'d.test.js').write_text("for (;;) {}\n")
    names = ('a.test.js', 'b.test.js', 'c.test.js', 'd.test.js')
    started = time.monotonic()
    run = adapter.run_tests(1, 'stall', 'mocha', base, [base/name for name in names], [], coverage=False)
    # Far below the limit of the whole run (test_class for every file, plus 60 seconds).
    assert time.monotonic()-started < 45
    assert run['timeouts'] == ['c.test.js', 'd.test.js'] and not run['crashes']
    # As after any run that does not finish, every file was run alone.
    runs = tmp_path/'exp/work/js/runs/stall'
    assert sorted(p.name for p in runs.iterdir()) == ['all', 'file-0', 'file-1', 'file-2', 'file-3']
    rows = [dict(id='a.test.js::a > passes', file='a.test.js'), dict(id='b.test.js::b > reads', file='b.test.js'),
            dict(id='c.test.js::c > ok', file='c.test.js'), dict(id='c.test.js::c > loops', file='c.test.js')]
    assert [m['state'] for m in classify(rows, run)] == ['pass', 'fail', 'timeout', 'timeout']
    # Without the endless files the same two files finish together, and the hook reaches b.test.js.
    run = adapter.run_tests(1, 'together', 'mocha', base, [base/'a.test.js', base/'b.test.js'], [], coverage=False)
    assert [m['state'] for m in classify(rows[:2], run)] == ['pass', 'pass']
    # A file that runs alone and does not finish is not run a second time.
    run = adapter.run_tests(1, 'stall-one', 'mocha', base, [base/'c.test.js'], [], coverage=False)
    assert run['timeouts'] == ['c.test.js']
    assert [p.name for p in (tmp_path/'exp/work/js/runs/stall-one').iterdir()] == ['all']


def test_interrupted_command_is_stopped(tmp_path, monkeypatch):
    import signal
    import sys
    from test_survival.js import adapter as module
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    adapter = module.JavaScriptAdapter(tmp_path/'exp', config)
    started, real = [], subprocess.Popen

    def recording(*args, **kwargs):
        started.append(real(*args, **kwargs))
        return started[-1]

    def interrupt(*_):
        raise KeyboardInterrupt

    monkeypatch.setattr(module.subprocess, 'Popen', recording)
    previous = signal.signal(signal.SIGALRM, interrupt)
    try:
        for stall in (None, (tmp_path/'events.jsonl', 30)):
            signal.setitimer(signal.ITIMER_REAL, 0.5)
            with pytest.raises(KeyboardInterrupt):
                adapter.execute([sys.executable, '-c', 'import time; time.sleep(60)'], tmp_path, tmp_path/'exp/sleep.log', 60, stall=stall)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    # Both commands were killed and reaped before the interrupt went on.
    assert [process.returncode for process in started] == [-signal.SIGKILL, -signal.SIGKILL]


def test_measurement_key_names_the_package_folder(tmp_path):
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.common import measurement_key
    keys = []
    for module in ('a', 'b'):
        config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm', 'module': module},
                                     generators=[{'name': 'ouedraogo', 'method': 'ouedraogo', 'impl': 'native'}]))
        keys.append(measurement_key(JavaScriptAdapter(tmp_path/'exp', config), 'abc', 'ouedraogo', [dict(id='x::y', file='x')]))
    assert keys[0] != keys[1]


def test_focal_context_is_rebuilt_for_another_package(tmp_path, monkeypatch):
    from test_survival.io import write_json
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.generators import context
    exp = tmp_path/'exp'
    write_json(exp/'results/anchor.json', dict(sha='abc'))
    write_json(exp/'population/scope.json', dict(classes=[dict(file='src/m.js', functions=['f'])]))
    for module in ('a', 'b'):
        (tmp_path/'checkout'/module/'src').mkdir(parents=True)
        (tmp_path/'checkout'/module/'src/m.js').write_text('exports.f = () => 1;\n')
    monkeypatch.setattr(JavaScriptAdapter, 'root', lambda self, index: tmp_path/'checkout'/self.module)
    monkeypatch.setattr(JavaScriptAdapter, 'package_name', lambda self, root: 'tiny-'+root.name)
    monkeypatch.setattr(JavaScriptAdapter, 'node', lambda self, *a, **k: {'f': 'f'})
    packages = []
    for module in ('a', 'a', 'b'):
        config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm', 'module': module}))
        packages.append(context.focal(exp, config)['package'])
    assert packages == ['tiny-a', 'tiny-a', 'tiny-b']
    with pytest.raises(RuntimeError, match='another package'):
        context.check_saved(dict(context='old'), context.fingerprint(context.focal(exp, config)), 'records')


def test_prompt_names_the_module_file_only_where_a_test_can_load_it(tmp_path, monkeypatch):
    if not shutil.which('node'):
        pytest.skip('Node.js is required')
    import re
    from test_survival.io import read_json, write_json
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.generators import context
    exp = tmp_path/'exp'
    write_json(exp/'results/anchor.json', dict(sha='abc'))
    twice = 'function twice(x) { return 2 * x; }\n'
    files = {'lib/open.js': twice+'exports.twice = twice;\nfunction inner() {}\n',
             # Keeps the process alive after it loads.
             'lib/class.js': 'module.exports = function build() { return 1; };\nsetInterval(() => {}, 1000);\n',
             'lib/broken.js': 'console.log("loading");\nthrow new Error("needs a browser");\n',
             # Names a CommonJS file already binds, and one a strict file cannot declare.
             'lib/module.js': twice+'exports.twice = twice;\n', 'lib/exports.js': twice+'exports.twice = twice;\n',
             'lib/eval.js': twice+'exports.twice = twice;\n', 'lib/it.js': twice+'exports.twice = twice;\n',
             # A path that does not fit between single quotes as it is.
             "lib/o'clock.js": twice+'exports.twice = twice;\n',
             # Keys that are not identifiers.
             'lib/odd.js': twice+'function half(x) { return x / 2; }\n'
                           'module.exports = {"times-two": twice, nested: {"a.b": half}};\n',
             # Prints JSON of its own when the process ends.
             'lib/loud.js': twice+'exports.twice = twice;\nconsole.log("{}");\n'
                            'process.on("exit", () => console.log(JSON.stringify({status: "finished"})));\n',
             # Reads a file of the folder tests run in while it loads.
             'lib/reads.js': twice+'exports.twice = twice;\nexports.name = JSON.parse(require("fs").readFileSync("./package.json")).name;\n',
             'index.js': 'exports.twice = require("./lib/open").twice;\n'}
    functions = {file: ['twice'] for file in files if file != 'index.js'}
    functions.update({'lib/open.js': ['twice', 'inner'], 'lib/class.js': ['build'], 'lib/broken.js': ['never'],
                      'lib/odd.js': ['twice', 'half']})
    write_json(exp/'population/scope.json', dict(classes=[dict(file=f, functions=names) for f, names in functions.items()]))
    for module, package in (('free', {}), ('closed', {'exports': {'.': './index.js'}})):
        root = tmp_path/'checkout'/module
        (root/'lib').mkdir(parents=True)
        (root/'package.json').write_text(json.dumps(dict(name='tiny-'+module, version='1.0.0', main='index.js', **package)))
        for file, text in files.items():
            (root/file).write_text(text)
    monkeypatch.setattr(JavaScriptAdapter, 'root', lambda self, index: tmp_path/'checkout'/self.module)
    monkeypatch.setattr(JavaScriptAdapter, 'node', lambda self, *a, **k: {'twice': 'twice'})
    monkeypatch.setattr(JavaScriptAdapter, 'runtime', lambda self: tmp_path/'no-runtime')

    def told(module):
        config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm', 'module': module}))
        focal = context.focal(exp, config)
        saved = (exp/'population/js-focal.json').read_bytes()
        access = context.module_access(exp, config, focal)
        assert (exp/'population/js-focal.json').read_bytes() == saved
        assert read_json(exp/'population/js-module-access.json')['identity']['context'] == focal['identity']
        return config, access, {m['key']: context.usage(focal, m, access.get(m['key'])) for m in focal['modules']}

    config, access, text = told('free')
    # A module that throws while it loads is reached through the package.
    assert sorted(access) == sorted(context.module_key(file) for file in functions if file != 'lib/broken.js')
    assert text['lib.open'].splitlines() == [
        "The module is the file `lib/open.js` of the npm package `tiny-free`. Import the module itself with "
        "`const open = require('tiny-free/lib/open');` and use Node's built-in `assert` module for assertions.",
        'Call the functions through the module: `twice` as `open.twice`.',
        'These functions are not exported by the module and can be tested only through the exported ones: `inner`.',
        "Use only Node's built-in modules and the package `tiny-free` in the test; do not import any other library."]
    assert 'Call the functions through the module: `build` as `class_`.' in text['lib.class']
    assert "Import the package with `const tiny_free = require('tiny-free');`" in text['lib.broken']
    assert {key: access[key]['variable'] for key in ('lib.module', 'lib.exports', 'lib.eval', 'lib.it')} == {
        'lib.module': 'module_', 'lib.exports': 'exports_', 'lib.eval': 'eval_', 'lib.it': 'it_'}
    assert '''Import the module itself with `const o_clock = require("tiny-free/lib/o'clock");`''' in text["lib.o'clock"]
    assert 'Call the functions through the module: `twice` as `odd["times-two"]`, `half` as `odd.nested["a.b"]`.' in text['lib.odd']
    # What the prompt says is run as a strict CommonJS test would run it: from a test folder, in the checkout.
    adapter = JavaScriptAdapter(exp, config)
    folder = adapter.root(0)/'.survival-generated/ouedraogo'
    adapter.link_modules(folder, adapter.root(0), [])
    for key in access:
        declaration = re.search(r'Import the module itself with `(const [^`]+)`', text[key]).group(1)
        calls = re.findall(r'`(\w+)` as `([^`]+)`', text[key])
        assert calls
        (folder/'said.test.js').write_text("'use strict';\nconst assert = require('assert');\n"+declaration+'\n'+''.join(
            f"assert.strictEqual(typeof {call}, 'function');\nassert.strictEqual({call}.name, '{name}');\n" for name, call in calls)
            + 'process.exit(0);\n')
        run = subprocess.run(['node', str(folder/'said.test.js')], cwd=adapter.root(0), capture_output=True, text=True)
        assert run.returncode == 0, (key, run.stderr)
    # An exports map that names only the entry point hides every module file.
    config, access, text = told('closed')
    assert access == {}
    assert text['lib.open'].splitlines() == [
        "The module is part of the npm package `tiny-closed`. Import the package with "
        "`const tiny_closed = require('tiny-closed');` and use Node's built-in `assert` module for assertions.",
        'Call the functions through the package: `twice` as `tiny_closed.twice`.',
        'These functions are not exported by the package and can be tested only through the exported ones: `inner`.',
        "Use only Node's built-in modules and the package `tiny-closed` in the test; do not import any other library."]


def test_module_access_is_checked_again_with_another_timeout_or_build(tmp_path, monkeypatch):
    if not shutil.which('node'):
        pytest.skip('Node.js is required')
    from test_survival.io import write_json
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.generators import context
    exp, root = tmp_path/'exp', tmp_path/'checkout'
    write_json(exp/'results/anchor.json', dict(sha='abc'))
    write_json(exp/'population/scope.json', dict(classes=[dict(file=f, functions=['twice']) for f in ('slow.js', 'dynamic.js')]))
    root.mkdir()
    twice = 'function twice(x) { return 2 * x; }\n'
    (root/'package.json').write_text(json.dumps(dict(name='tiny-slow', version='1.0.0', main='slow.js')))
    (root/'slow.js').write_text('const end = Date.now() + 2500;\nwhile (Date.now() < end);\n'+twice+'exports.twice = twice;\n')
    # Exposes its function under a name the build writes.
    (root/'dynamic.js').write_text(twice+'module.exports = {[require("./alias.json")]: twice};\n')
    monkeypatch.setattr(JavaScriptAdapter, 'root', lambda self, index: root)
    monkeypatch.setattr(JavaScriptAdapter, 'node', lambda self, *a, **k: {'twice': 'twice'})
    monkeypatch.setattr(JavaScriptAdapter, 'runtime', lambda self: tmp_path/'no-runtime')

    def checked(seconds, script, alias):
        (root/'alias.json').write_text(json.dumps(alias))
        config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'},
                                     javascript={'build_script': script}, runner={'timeouts': {'compile': seconds}}))
        access = context.module_access(exp, config, context.focal(exp, config))
        return sorted(access), access['dynamic']['functions'][0]['call']

    assert checked(1, 'one', 'double') == (['dynamic'], 'dynamic.double')
    # Nothing a saved result is checked against changed: it is reused.
    assert checked(1, 'one', 'scale') == (['dynamic'], 'dynamic.double')
    assert checked(1, 'two', 'scale') == (['dynamic'], 'dynamic.scale')
    assert checked(30, 'two', 'scale') == (['dynamic', 'slow'], 'dynamic.scale')


MOCHA_HOOKS = """const assert = require('assert');
describe('each', () => {
  afterEach(function () { if (this.currentTest.title === 'second') throw new Error('teardown'); });
  it('first', () => {});
  it('second', () => {});
  it('third', () => {});
});
describe('before all', () => { before(() => { throw new Error('setup'); }); it('never', () => {}); });
describe('after all', () => { after(() => { throw new Error('cleanup'); }); it('ran', () => {}); });
describe('plain', () => { it('ok', () => {}); it('bad', () => assert.strictEqual(1, 2)); });
"""

MOCHA_ESM = """import assert from 'node:assert';
const value = await Promise.resolve(3);
describe('esm', () => { it('top-level await', () => assert.strictEqual(value, 3)); });
"""


@pytest.mark.javascript_integration
def test_mocha_harness_hook_failures_and_es_modules(tmp_path):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.js.adapter import JavaScriptAdapter
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    runtime = JavaScriptAdapter(tmp_path/'exp', config).runtime()
    tests = tmp_path/'tests'
    tests.mkdir()
    (tests/'hooks.test.js').write_text(MOCHA_HOOKS)
    (tests/'esm.test.mjs').write_text(MOCHA_ESM)
    out = tmp_path/'out.jsonl'
    spec = dict(root=str(tests), production=[], runner='mocha', base=str(tests), out=str(out), timeout_ms=5000, coverage=False,
                files=[str(tests/'hooks.test.js'), str(tests/'esm.test.mjs')], mocha=str(runtime/'node_modules/mocha'))
    (tmp_path/'spec.json').write_text(json.dumps(spec))
    subprocess.run(['node', str(runtime/'harness.js'), str(tmp_path/'spec.json')], check=True, timeout=60)
    events = [json.loads(line) for line in out.read_text().splitlines()]
    units = {e['id']: (e['state'], e['message'].split(':')[0]) for e in events if e['event'] == 'unit'}
    assert units == {
        'hooks.test.js::each > first': ('pass', ''),
        'hooks.test.js::each > second': ('fail', '"after each" hook failed'),
        'hooks.test.js::before all > never': ('fail', '"before all" hook failed'),
        'hooks.test.js::after all > ran': ('fail', '"after all" hook failed'),
        'hooks.test.js::plain > ok': ('pass', ''),
        'hooks.test.js::plain > bad': ('fail', 'AssertionError [ERR_ASSERTION]'),
        'esm.test.mjs::esm > top-level await': ('pass', ''),
    }
    assert not [e for e in events if e['event'] == 'load-error']
    assert events[-1]['event'] == 'done'


@pytest.mark.javascript_integration
def test_mocha_harness_runs_files_after_a_suite_that_fails_to_load(tmp_path):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.js.adapter import JavaScriptAdapter
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    runtime = JavaScriptAdapter(tmp_path/'exp', config).runtime()
    tests = tmp_path/'tests'
    tests.mkdir()
    # a's root hook must survive; b's root hook, throwing hook and .only must not
    # reach the other files.
    (tests/'a.test.js').write_text("beforeEach(function () { this.fromA = 1; });\n"
                                   "describe('a', () => { it('ok', () => {}); });\n")
    (tests/'b.test.js').write_text("beforeEach(function () { this.fromBroken = 42; });\n"
                                   "afterEach(() => { throw new Error('hook from b'); });\n"
                                   "it.only('ghost', () => {});\n"
                                   "describe('b', () => { it('never', () => {}); const f = undefined; f(); });\n")
    (tests/'c.test.js').write_text("const assert = require('assert');\n"
                                   "describe('c', () => { it('ok', function () { assert.strictEqual(this.fromA, 1); });\n"
                                   "  it('isolated', function () { assert.strictEqual(this.fromBroken, undefined); });\n"
                                   "  it('bad', () => assert.strictEqual(1, 2)); });\n"
                                   "it('top', () => {});\n")
    out = tmp_path/'out.jsonl'
    spec = dict(root=str(tests), production=[], runner='mocha', base=str(tests), out=str(out), timeout_ms=5000, coverage=False,
                files=[str(tests/f) for f in ('a.test.js', 'b.test.js', 'c.test.js')], mocha=str(runtime/'node_modules/mocha'))
    (tmp_path/'spec.json').write_text(json.dumps(spec))
    subprocess.run(['node', str(runtime/'harness.js'), str(tmp_path/'spec.json')], check=True, timeout=60)
    events = [json.loads(line) for line in out.read_text().splitlines()]
    units = {e['id']: e['state'] for e in events if e['event'] == 'unit'}
    assert units == {'a.test.js::a > ok': 'pass', 'c.test.js::c > ok': 'pass', 'c.test.js::c > isolated': 'pass',
                     'c.test.js::c > bad': 'fail', 'c.test.js::top': 'pass'}
    assert [e['file'] for e in events if e['event'] == 'load-error'] == ['b.test.js']
    assert events[-1]['event'] == 'done'


@pytest.mark.javascript_integration
def test_shrinking_scope_on_resume_matches_a_clean_run(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    repo = tmp_path/'repo'
    (repo/'src').mkdir(parents=True)
    (repo/'test').mkdir()
    (repo/'package.json').write_text(json.dumps(PACKAGE))
    (repo/'src/stats.js').write_text(SOURCE_V1)
    (repo/'src/extra.js').write_text('function twice(x) {\n  return 2 * x;\n}\nmodule.exports = { twice };\n')
    (repo/'index.js').write_text('module.exports = Object.assign({}, require("./src/stats.js"), require("./src/extra.js"));\n')
    (repo/'test/mean.test.js').write_text(DEV_TEST)
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)

    def commit(message):
        subprocess.run(['git', '-C', str(repo), 'add', '-A'], check=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', message], check=True)

    commit('t')
    subprocess.run(['git', '-C', str(repo), 'tag', 'v1'], check=True)
    (repo/'src/stats.js').write_text(SOURCE_V2)
    commit('change')
    monkeypatch.setenv('OPENROUTER_API_KEY', 'stub')
    from test_survival import config as cfg, pipeline
    from test_survival.model import openrouter

    def fake_send(self, directory, body, prompt, key):
        name = 'twice' if 'twice' in prompt and 'function mean' not in prompt else 'sum'
        test = GENERATED if name == 'sum' else GENERATED.replace("describe('sum'", "describe('twice'").replace(
            "tiny_stats.sum([1, 2]), 3", "tiny_stats.twice(2), 4")
        text = '###Test START##\n'+test+'###Test END##'
        (directory/'response.md').write_text(text)
        return dict(status='ok', http_status=200), text

    monkeypatch.setattr(openrouter.OpenRouter, '_send', fake_send)

    def experiment(folder, classes):
        folder.mkdir(exist_ok=True)
        data = {'name': 'tiny', 'project': {'repo': str(repo), 'language': 'javascript', 'build': 'npm'}, 'anchor': 'v1',
                'range': {'branch': 'main'},
                'javascript': {'dev_runner': 'mocha', 'import_rewrite': {'../index.js': 'tiny-stats'}},
                'scope': {'rule': 'explicit', 'classes': classes},
                'survival': {'execution': 'batch'}, 'coverage': {'universe': 'production'},
                'generators': [{'name': 'ouedraogo', 'method': 'ouedraogo', 'impl': 'native', 'params': {'prompts': ['ZSL']}}]}
        (folder/'experiment.yaml').write_text(json.dumps(data))
        pipeline.run(folder, cfg.load(folder), no_panel=True, no_progress=True)
        frozen = json.loads((folder/'results/frozen-denominators.json').read_text())
        return [r['id'] for r in frozen['ouedraogo']], (folder/'results/survival.csv').read_text()

    resumed = tmp_path/'resumed'
    wide, _ = experiment(resumed, ['src/stats.js', 'src/extra.js'])
    assert len(wide) == 2
    narrowed = experiment(resumed, ['src/stats.js'])
    clean = experiment(tmp_path/'clean', ['src/stats.js'])
    assert narrowed[0] == clean[0] == ['round1/sources/src.stats/ZSL/stats.test.js::sum > doesn\'t drop items']
    assert [r.split(',')[5:] for r in narrowed[1].splitlines()] == [r.split(',')[5:] for r in clean[1].splitlines()]


REQUIRE_CASES = [
    # (test code, expected after the rule; None = unchanged)
    ("const mean = require('../src/stats.js');\nassert.strictEqual(mean([1, 3]), 2);",
     "const mean = require('tiny-stats').mean;\nassert.strictEqual(mean([1, 3]), 2);"),
    ("const mean = require('../src/stats.js').mean;\nassert.strictEqual(mean([1, 3]), 2);",
     "const mean = require('tiny-stats').mean;\nassert.strictEqual(mean([1, 3]), 2);"),
    ("const stats = require('../../src/stats');\nassert.strictEqual(stats.mean([1, 3]), 2);",
     "const stats = require('tiny-stats');\nassert.strictEqual(stats.mean([1, 3]), 2);"),
    ("const { mean } = require('../src/stats');\nassert.strictEqual(mean([1, 3]), 2);",
     "const { mean } = require('tiny-stats');\nassert.strictEqual(mean([1, 3]), 2);"),
    ("const expected = require('../../fixtures/stats.js');", None),
    ("const text = \"const stats = require('../src/stats.js');\";", None),
    ("// const mean = require('../src/stats.js')\nconst mean = require('./stats');", None),
    ("const s = require('../src/stats.js');\nhelper(s);", None),
    # Other files that normalize to the same name are different Node targets.
    ("const expected = require('../../src/stats.cjs');\nexpected([1]);", None),
    ("const expected = require('../../src/stats/index.js');\nexpected([1]);", None),
]


@pytest.mark.parametrize('code, expected', REQUIRE_CASES)
def test_ktester_loads_the_focal_module_through_the_package(code, expected):
    pytest.importorskip('tree_sitter_javascript')
    from test_survival.js.generators.ktester import retarget_requires
    values = dict(package='tiny-stats', variable='tiny_stats', suite_title="'mean'", member='.mean')
    assert retarget_requires(code, values, 'src/stats.js') == (code if expected is None else expected)


def test_ktester_cases_with_nan_are_saved(tmp_path):
    from test_survival.io import read_json, write_json
    from test_survival.js.generators.extraction import json_block
    from test_survival.js.generators.ktester import TestCases, json_safe
    cases = TestCases()
    cases.merge(json_block('```json\n{"group": "empty", "cases": [{"input": [[]], "output": NaN}, '
                           '{"input": [[1e999]], "output": Infinity}, {"input": [[-1e999]], "output": -Infinity}]}\n```'))
    assert 'NaN' in str(cases)  # the prompt keeps the JavaScript value
    write_json(tmp_path/'cases.json', json_safe(cases.to_list()))
    saved = read_json(tmp_path/'cases.json')
    assert [c['output'] for c in saved[0]['cases']] == ['NaN', 'Infinity', '-Infinity']


def test_ktester_index_module_paths_match_both_ways():
    from test_survival.js.generators.ktester import names_focal
    assert names_focal('../src/math/index.js', 'src/math/index.js')
    assert names_focal('../src/math', 'src/math/index.js')
    assert not names_focal('./math', 'src/math/index.js')
    assert not names_focal('../lib/math', 'src/math/index.js')
    # `../src/math` resolves to src/math.js first when that file exists.
    assert not names_focal('../src/math', 'src/math/index.js', exists=lambda path: path == 'src/math.js')
    assert names_focal('../src/math/index', 'src/math/index.js', exists=lambda path: path == 'src/math.js')
    assert not names_focal('../src/stats.cjs', 'src/stats.js')
    assert not names_focal('../src/stats/index.js', 'src/stats.js')


@pytest.mark.javascript_integration
def test_ktester_retargeted_requires_run(tmp_path):
    if not shutil.which('node'):
        pytest.skip('Node.js is required')
    pytest.importorskip('tree_sitter_javascript')
    from test_survival.js.generators.ktester import retarget_requires
    package = tmp_path/'node_modules/tiny-stats'
    package.mkdir(parents=True)
    (package/'index.js').write_text('exports.mean = (x) => x.reduce((a, b) => a + b, 0) / x.length;\n')
    folder = tmp_path/'generated/sources'
    folder.mkdir(parents=True)
    values = dict(package='tiny-stats', variable='tiny_stats', suite_title="'mean'", member='.mean')
    for number, (code, expected) in enumerate(REQUIRE_CASES[:4]):
        (folder/f'case{number}.js').write_text("const assert = require('assert');\n"+retarget_requires(code, values, 'src/stats.js'))
        out = subprocess.run(['node', str(folder/f'case{number}.js')], capture_output=True, text=True)
        assert out.returncode == 0, out.stderr


@pytest.mark.javascript_integration
def test_ktester_keeps_requires_that_node_resolves_elsewhere(tmp_path):
    if not shutil.which('node'):
        pytest.skip('Node.js is required')
    pytest.importorskip('tree_sitter_javascript')
    from test_survival.js.generators.ktester import node_resolver, retarget_requires
    root = tmp_path/'project'
    files = {
        'src/stats.js': 'exports.mean = () => 0;',
        'src/stats/index.js': 'module.exports = () => 1;',
        'src/math/index.js': 'exports.mean = () => 0;',
        'src/math/package.json': '{"main": "reference.cjs"}',
        'src/math/reference.cjs': 'module.exports = () => 2;',
        'src/core/stats.js': 'exports.mean = () => 0;',
        'core/stats.js': 'module.exports = () => 3;',
    }
    for name, text in files.items():
        (root/name).parent.mkdir(parents=True, exist_ok=True)
        (root/name).write_text(text)
    # The test is measured two folders below the package root; the folder
    # need not exist yet.
    resolve = node_resolver(root/'generated/sources')
    values = dict(package='tiny-stats', variable='tiny_stats', suite_title="'mean'", member='.mean')

    def rule(code, module_file):
        exists = lambda path: (root/path).is_file()
        return retarget_requires(code, values, module_file, exists, resolve, root/module_file)

    # Node loads another file: the comparison keeps its reference.
    for spec, module_file in (('../../src/stats/', 'src/stats.js'), ('../../src/stats/', 'src/stats/index.js'),
                              ('../../src/math', 'src/math/index.js'), ('../../core/stats.js', 'src/core/stats.js')):
        code = f"const expected = require('{spec}');\nassert.strictEqual(mean([1]), expected([1]));"
        if spec == '../../src/stats/' and module_file == 'src/stats/index.js':
            assert rule(code, module_file) == code.replace(f"require('{spec}')", "require('tiny-stats').mean")
        else:
            assert rule(code, module_file) == code, spec
    # Node loads the focal file, or the path does not resolve: the package.
    assert rule("const mean = require('../../src/stats.js');\nmean([1]);", 'src/stats.js') == "const mean = require('tiny-stats').mean;\nmean([1]);"
    assert rule("const mean = require('../src/stats.js');\nmean([1]);", 'src/stats.js') == "const mean = require('tiny-stats').mean;\nmean([1]);"
    assert rule("const mean = require('../src/math');\nmean([1]);", 'src/math/index.js') == "const mean = require('tiny-stats').mean;\nmean([1]);"


FOCAL = dict(package='tiny-stats', variable='tiny_stats', modules=[])
STATS = dict(key='src.stats', file='src/stats.js', source='', functions=[
    dict(name='mean', access='mean', aliases=[]), dict(name='spread', access=None, aliases=[]),
    dict(name='inner', access=None, aliases=[]), dict(name='total', access='sum', aliases=[]),
    dict(name='borrowed', access=None, aliases=[])])
# `borrowed` is exposed by the module under that name, but the function it exposes is another file's.
STATS_ACCESS = dict(specifier='tiny-stats/src/stats', variable='stats', functions=[
    dict(name='mean', call='stats.mean', own='stats.mean'), dict(name='spread', call='stats.spread', own='stats.spread'),
    dict(name='inner', call=None, own=None), dict(name='total', call=None, own=None),
    dict(name='borrowed', call='stats.borrowed', own=None)])
STATS_EXPOSED = [dict(name='mean', keys=['mean']), dict(name='total', keys=['sum'])]


def test_a_function_is_reached_through_its_module_or_else_the_package():
    from test_survival.js.generators.context import reach
    mean, spread, inner, total, borrowed = STATS['functions']
    # The module file where a test can load it and it exposes the function.
    how = reach(FOCAL, STATS, spread, STATS_ACCESS, STATS_EXPOSED)
    assert (how['holder'], how['loads'], how['specifier'], how['variable'], how['call'], how['keys'], how['member']) == (
        'module', 'tiny-stats/src/stats', "'tiny-stats/src/stats'", 'stats', 'stats.spread', None, '.spread')
    assert how['usage'] == (
        "The test loads the focal module itself, the file `src/stats.js` of the npm package `tiny-stats`, with "
        "`const stats = require('tiny-stats/src/stats');` and calls the focal function as `stats.spread`. "
        "Use only Node's built-in modules and the package `tiny-stats` in the test; do not import any other library.")
    assert reach(FOCAL, STATS, mean, STATS_ACCESS, STATS_EXPOSED)['call'] == 'stats.mean'
    # The package where only the package exposes it, or the module file cannot be loaded.
    how = reach(FOCAL, STATS, total, STATS_ACCESS, STATS_EXPOSED)
    assert (how['holder'], how['loads'], how['variable'], how['call'], how['keys'], how['member']) == (
        'package', 'tiny-stats', 'tiny_stats', 'tiny_stats.sum', ['sum'], '.sum')
    assert how['usage'] == (
        "The test loads the npm package `tiny-stats` with `const tiny_stats = require('tiny-stats');` and calls the "
        "focal function as `tiny_stats.sum`. "
        "Use only Node's built-in modules and the package `tiny-stats` in the test; do not import any other library.")
    assert reach(FOCAL, STATS, mean, None, STATS_EXPOSED)['call'] == 'tiny_stats.mean'
    # The package itself is the function, or exposes it under a key that is not an identifier.
    how = reach(FOCAL, STATS, mean, None, [dict(name='mean', keys=[])])
    assert (how['call'], how['member']) == ('tiny_stats', '') and 'calls the focal function as `tiny_stats`.' in how['usage']
    how = reach(FOCAL, STATS, mean, None, [dict(name='mean', keys=['the-mean', 'a.b'])])
    assert (how['call'], how['member']) == ('tiny_stats["the-mean"]["a.b"]', '["the-mean"]["a.b"]')
    # No name leads to it, or the name leads to another file's function: not a target.
    assert reach(FOCAL, STATS, inner, STATS_ACCESS, STATS_EXPOSED) is None and reach(FOCAL, STATS, spread) is None
    assert reach(FOCAL, STATS, borrowed, STATS_ACCESS, STATS_EXPOSED) is None


def ktester_generator(tmp_path, monkeypatch, access, exposed, paths=None):
    """A KTester group over STATS whose model calls are not made."""
    from test_survival.js.generators import ktester
    config = validate(javascript(generators=[{'name': 'ktester', 'method': 'ktester', 'impl': 'native'}]))
    monkeypatch.setenv('OPENROUTER_API_KEY', 'stub')
    focal = dict(FOCAL, modules=[dict(STATS, functions=STATS['functions']+[dict(name='mean', access='mean', aliases=[])])])
    monkeypatch.setattr(ktester, 'focal', lambda exp, config: focal)
    monkeypatch.setattr(ktester, 'module_access', lambda exp, config, context: access)
    monkeypatch.setattr(ktester, 'package_access', lambda exp, config, context: exposed)
    monkeypatch.setattr(ktester, 'package_paths', lambda exp, config, context: paths or {})
    return ktester, ktester.KTesterJavaScript(tmp_path, config, config['generators'][0]), focal


def test_ktester_targets_every_function_a_test_can_reach(tmp_path, monkeypatch):
    pytest.importorskip('tree_sitter_javascript')
    seen = []

    def record(self, directory, context, made_from, module, function, how):
        seen.append((function['name'], how['holder'], how['call']))
        return dict(file=None, calls=[])

    for access, expected in (
            # Through the module file: what it exposes, and through the package what only that exposes.
            ({'src.stats': STATS_ACCESS}, [('mean', 'module', 'stats.mean'), ('spread', 'module', 'stats.spread'),
                                           ('total', 'package', 'tiny_stats.sum')]),
            # A module file that tests cannot load: the functions the package exposes.
            ({}, [('mean', 'package', 'tiny_stats.mean'), ('total', 'package', 'tiny_stats.sum')])):
        ktester, generator, _ = ktester_generator(tmp_path, monkeypatch, access, {'src.stats': STATS_EXPOSED})
        monkeypatch.setattr(ktester.KTesterJavaScript, 'process', record)
        seen.clear()
        generator.generate(1)
        # `mean` is listed twice in the scope and is one target.
        assert sorted(seen) == expected


def test_a_function_without_a_name_is_reached_by_its_path():
    from test_survival.js.generators.context import held, path_name, reach_path
    module = dict(STATS, source='function Stats() {}\nStats.prototype.add = function (x) {\n};\nconst note = `add`; Stats.sum = function () {};\n')
    rule = "Use only Node's built-in modules and the package `tiny-stats` in the test; do not import any other library."
    loads = "The test loads the npm package `tiny-stats` with `const tiny_stats = require('tiny-stats');` and calls the focal function as "
    # A method: the prompt says where the function begins and that a test calls it on an object.
    how = reach_path(FOCAL, module, dict(keys=['Stats', 'prototype', 'add'], line=2))
    assert (how['holder'], how['loads'], how['variable'], how['call'], how['keys'], how['member']) == (
        'package', 'tiny-stats', 'tiny_stats', 'tiny_stats.Stats.prototype.add', ['Stats', 'prototype', 'add'], '.Stats.prototype.add')
    assert how['usage'] == (
        loads+"`tiny_stats.Stats.prototype.add`. In the focal module it is the function that begins on the line "
        "`Stats.prototype.add = function (x) {`. It is a method of the objects that `tiny_stats.Stats` creates: a test calls it "
        "on such an object, not through `prototype`. "+rule)
    # No line is known (a bundle whose map names none), the line is not in the file, or it would break the quoting.
    for line in (None, 0, 9, 4):
        assert reach_path(FOCAL, module, dict(keys=['Stats', 'sum'], line=line))['usage'] == loads+'`tiny_stats.Stats.sum`. '+rule
    # A property that is itself called `prototype` is no method.
    assert 'method' not in reach_path(FOCAL, module, dict(keys=['prototype'], line=None))['usage']
    # The path names the function and its files; a digest tells apart what the path alone would not.
    assert path_name(['Stats', 'prototype', 'add']) == 'Stats.prototype.add' and path_name(['a-b', 'c_1']) == 'a-b.c_1'
    assert re.fullmatch(r'mean-[0-9a-f]{8}', path_name(['mean'], {'mean'}))
    assert re.fullmatch(r'by\.a_b-[0-9a-f]{8}', path_name(['by', 'a/b']))
    assert path_name(['by', 'a/b']) != path_name(['by', 'a b']) and re.fullmatch(r'package-[0-9a-f]{8}', path_name([]))
    assert re.fullmatch(r'a_b-[0-9a-f]{8}', path_name(['a$b'])) and re.fullmatch(r'x{120}-[0-9a-f]{8}', path_name(['x'*121]))
    # A method is told by the path that holds it, not by an object that inherits it.
    assert held([(['zero', 'add'], False), (['Stats', 'prototype', 'add'], True)]) == [['Stats', 'prototype', 'add']]
    assert held([(['zero', 'add'], False)]) == [['zero', 'add']]


def test_ktester_targets_a_function_only_a_package_path_names(tmp_path, monkeypatch):
    pytest.importorskip('tree_sitter_javascript')
    from test_survival.io import read_json, write_json
    seen = []

    def record(self, directory, context, made_from, module, function, how):
        seen.append((function['name'], function['stem'], how['holder'], how['call']))
        return dict(id=function['ident'], file=None, calls=[])

    # The scope lists `mean` and `total`, which the package exposes by name. The file also defines a
    # method, a function under a key that is no file name, and one under a key the scope's own `mean` has.
    paths = {'src.stats': [dict(keys=['Stats', 'prototype', 'add'], line=None), dict(keys=['by', 'a/b'], line=None),
                           dict(keys=['mean'], line=None)]}
    ktester, generator, _ = ktester_generator(tmp_path, monkeypatch, {}, {'src.stats': STATS_EXPOSED}, paths)
    monkeypatch.setattr(ktester.KTesterJavaScript, 'process', record)
    generator.generate(1)
    assert len(seen) == 5 and {holder for _, _, holder, _ in seen} == {'package'}
    # The prompts call a function that has only a path by that path; its files go by a name that is theirs alone.
    names = {call: sorted((name, stem) for name, stem, _, reached in seen if reached == call) for _, _, _, call in seen}
    assert names['tiny_stats.sum'] == [('total', 'total')]
    assert names['tiny_stats.Stats.prototype.add'] == [('Stats.prototype.add', 'Stats.prototype.add')]
    (name, stem), = names['tiny_stats.by["a/b"]']
    assert name == 'by.a/b' and re.fullmatch(r'by\.a_b-[0-9a-f]{8}', stem)
    # `tiny_stats.mean` is reached twice: the scope's `mean` and a function that has only that path.
    assert names['tiny_stats.mean'][0] == ('mean', 'mean') and names['tiny_stats.mean'][1][0] == 'mean'
    assert re.fullmatch(r'mean-[0-9a-f]{8}', names['tiny_stats.mean'][1][1])
    # The round says by which rule its targets were chosen, beside its records.
    directory = tmp_path/'generated/ktester/round1'
    assert len(read_json(directory/'generation.json')) == 5
    said = read_json(directory/'targets.json')
    assert (said['rule'], said['targets']) == (ktester.TARGETS, 5)
    # ... and the id and the test file of each, which a later run holds its own against.
    assert said['files']['src.stats.mean'] == 'sources/src.stats/mean.test.js' and len(set(said['files'].values())) == 5
    assert ktester.other_rule(tmp_path, dict(name='ktester')) == []
    # So does a round that finds no target. One saved before rounds said their rule does not, and
    # is a round of another rule also when it is empty: this rule can find targets where that found none.
    ktester, generator, _ = ktester_generator(tmp_path, monkeypatch, {}, {})
    monkeypatch.setattr(ktester.KTesterJavaScript, 'process', record)
    generator.generate(2)
    assert read_json(tmp_path/'generated/ktester/round2/generation.json') == []
    assert read_json(tmp_path/'generated/ktester/round2/targets.json') == dict(rule=ktester.TARGETS, repair=ktester.KTESTER_REPAIR_RULE, max_tokens=16384, targets=0, files={})
    assert ktester.other_rule(tmp_path, dict(name='ktester')) == []
    for number, legacy in ((3, []), (4, [dict(id='src.stats.mean', file=None, calls=[])])):
        write_json(tmp_path/f'generated/ktester/round{number}/generation.json', legacy)
    assert ktester.other_rule(tmp_path, dict(name='ktester')) == [
        tmp_path/f'generated/ktester/round{number}/generation.json' for number in (3, 4)]


def test_ktester_gives_every_target_of_a_round_files_of_its_own(tmp_path, monkeypatch):
    pytest.importorskip('tree_sitter_javascript')
    from test_survival.js.generators import ktester
    # A module key and a name are joined by a dot and both can hold dots.
    def names(targets):
        return [name for name, _ in ktester.identified(targets)]

    assert ktester.identified([('src.a.b', 'calc', None), ('src.a', 'b.calc', ['b', 'calc'])])[0] == ('calc', 'src.a.b.calc')
    second, ident = ktester.identified([('src.a.b', 'calc', None), ('src.a', 'b.calc', ['b', 'calc'])])[1]
    assert re.fullmatch(r'b\.calc-[0-9a-f]{8}', second) and ident == 'src.a.'+second
    # Names that differ where the repair folder or a file system does not: `$` is written `_` there, case can be lost.
    found = names([('m', 'a$b', None), ('m', 'a_b', None), ('m', 'Total', None), ('m', 'total', None), ('m', 'Total', ['Total'])])
    assert found[0] == 'a$b' and re.fullmatch(r'a_b-[0-9a-f]{8}', found[1])
    assert found[2] == 'Total' and re.fullmatch(r'total-[0-9a-f]{8}', found[3]) and re.fullmatch(r'Total-[0-9a-f]{8}', found[4])
    assert len({ktester.stored('m.'+name) for name in found}) == 5
    # The same names in the same order every time, and nothing changes where nothing is shared.
    assert names([('m', 'a', None), ('m', 'b.c', ['b', 'c']), ('n', 'a', None)]) == ['a', 'b.c', 'a']
    # An id is part of longer file names, so it is bounded whatever the module key and the path are; ids that
    # were cut still differ, also where the uncut ones differ only in what a folder name or a file system loses.
    long = [('src.lib.'+'l'*112+'.calc', 'x', ['a'*119, 'go']), ('src.lib.'+'l'*112+'.calc', 'x', ['a'*119, 'Go']),
            ('src.lib.'+'l'*112+'.calc', 'x', ['a'*119, 'g$']), ('src.lib.'+'l'*112+'.calc', 'x', ['a'*119, 'g_']),
            ('k'*300, 'f'*200, None), ('k'*300, 'F'*200, None), ('m', '\u00e9'*100, None)]
    found = ktester.identified(long)
    assert all(len(ident.encode()) <= ktester.ID_BYTES and len(name.encode()) <= 200 for name, ident in found)
    assert len({ktester.stored(ident) for _, ident in found}) == len(found)
    assert len({(key.casefold(), name.casefold()) for (key, _, _), (name, _) in zip(long, found)}) == len(found)
    assert found == ktester.identified(long) and len(ktester.fitted('k'*300).encode()) == ktester.ID_BYTES
    # At the bound: two paths that differ in case only, with ids of 180 bytes (not cut: the ids would be one on a
    # file system that does not tell case apart) and of 181 (cut: their digests differ, their test files would be one).
    for width in (51, 52):
        folder = 'src.lib.'+'l'*112+'.calc'
        pair = [(folder, 'x', ['a'*width, 'Go']), (folder, 'x', ['a'*width, 'go'])]
        assert [len(f'{folder}.{".".join(keys)}'.encode()) for _, _, keys in pair] == [width+129]*2
        (first, one), (second, other) = ktester.identified(pair)
        assert first == 'a'*width+'.Go' and re.fullmatch('a'*width+r'\.go-[0-9a-f]{8}', second)
        assert ktester.stored(one) != ktester.stored(other) and max(len(one.encode()), len(other.encode())) <= ktester.ID_BYTES

    # A round whose two modules would share an id: every target is generated, each in files of its own.
    config = validate(javascript(generators=[{'name': 'ktester', 'method': 'ktester', 'impl': 'native'}]))
    monkeypatch.setenv('OPENROUTER_API_KEY', 'stub')
    modules = [dict(key='src.a', file='src/a.js', source='exports.b = { calc(x) { return x * 2; } };\n', functions=[]),
               dict(key='src.a.b', file='src/a.b.js', source='exports.calc = function calc(x) { return x * 3; };\n',
                    functions=[dict(name='calc', access='calc', aliases=[])])]
    focal = dict(FOCAL, modules=modules)
    monkeypatch.setattr(ktester, 'focal', lambda exp, config: focal)
    monkeypatch.setattr(ktester, 'module_access', lambda exp, config, context: {})
    monkeypatch.setattr(ktester, 'package_access', lambda exp, config, context: {'src.a.b': [dict(name='calc', keys=['calc'])]})
    monkeypatch.setattr(ktester, 'package_paths', lambda exp, config, context: {'src.a': [dict(keys=['b', 'calc'], line=1)]})
    made = []

    def record(self, directory, context, made_from, module, function, how):
        made.append((function['ident'], f'sources/{module["key"]}/{function["stem"]}.test.js', function['name'], how['call']))
        return dict(id=function['ident'], file=None, calls=[])

    monkeypatch.setattr(ktester.KTesterJavaScript, 'process', record)
    ktester.KTesterJavaScript(tmp_path, config, config['generators'][0]).generate(1)
    assert [(name, call) for _, _, name, call in made] == [('calc', 'tiny_stats.calc'), ('b.calc', 'tiny_stats.b.calc')]
    assert made[0][0] == 'src.a.b.calc' and re.fullmatch(r'src\.a\.b\.calc-[0-9a-f]{8}', made[1][0])
    assert len({ident for ident, _, _, _ in made}) == len({file for _, file, _, _ in made}) == 2


def test_ktester_checks_every_saved_generation_before_a_model_call(tmp_path, monkeypatch):
    pytest.importorskip('tree_sitter_javascript')
    from test_survival.io import write_json
    from test_survival.js.generators.context import fingerprint
    ktester, generator, focal = ktester_generator(tmp_path, monkeypatch, {'src.stats': STATS_ACCESS}, {'src.stats': STATS_EXPOSED})
    made = []
    monkeypatch.setattr(ktester.KTesterJavaScript, 'process',
                        lambda self, directory, context, made_from, module, function, how: made.append(function['name']) or dict(file=None, calls=[]))
    module = focal['modules'][0]
    record = tmp_path/'generated/ktester/round1/records/src.stats.total.json'
    # A round that was begun and does not say this rule was begun by another version, which can have named its
    # targets another way: its calls would not be found and would be made again. Nothing is generated.
    write_json(record, dict(id='src.stats.total', file=None, calls=[]))
    with pytest.raises(RuntimeError, match=r'generated/ktester/round1 was begun by a version.*--group ktester --force'):
        generator.generate(1)
    assert made == [] and not (tmp_path/'generated/ktester/round1/targets.json').exists()
    record.unlink()
    (tmp_path/'generated/ktester/round1/runs/src.stats.total/init').mkdir(parents=True)
    with pytest.raises(RuntimeError, match='was begun by a version'):
        generator.generate(1)
    assert made == []
    (tmp_path/'generated/ktester/round1/runs/src.stats.total/init').rmdir()
    (tmp_path/'generated/ktester/round1/runs/src.stats.total').rmdir()
    # A later round that was begun so stops the run before it goes through the rounds before it.
    (tmp_path/'generated/ktester/round2/runs/src.stats.total/init').mkdir(parents=True)
    with pytest.raises(RuntimeError, match=r'generated/ktester/round2 was begun by a version'):
        generator.generate(1)
    assert made == [] and not (tmp_path/'generated/ktester/round1/targets.json').exists()
    shutil.rmtree(tmp_path/'generated/ktester/round2')
    # A round says its rule and the files of its targets from its first step, so one this version began goes on.
    placed = {f'src.stats.{name}': f'sources/src.stats/{name}.test.js' for name in ('mean', 'spread', 'total')}
    said = tmp_path/'generated/ktester/round1/targets.json'
    write_json(record, dict(id='src.stats.total', file=None, calls=[]))
    # One that says the rule and other files, or none and has not ended, was named another way.
    for other in (dict(placed, **{'src.stats.total': 'sources/src.stats/Total.test.js'}),
                  {ident: file for ident, file in placed.items() if ident != 'src.stats.total'}, None):
        write_json(said, dict(rule=ktester.TARGETS, repair=ktester.KTESTER_REPAIR_RULE, targets=3, **({} if other is None else dict(files=other))))
        with pytest.raises(RuntimeError, match=r'generated/ktester/round1 was begun by a version that chose or named its targets'):
            generator.generate(1)
        assert made == []
    # One that says these files and not this repair rule (a round of the version that repaired a file until every
    # test of it passed says none) kept other files and made other calls: it is not gone on with either.
    for other in (dict(), dict(repair='until-every-test-passed')):
        write_json(said, dict(rule=ktester.TARGETS, targets=3, files=placed, **other))
        with pytest.raises(RuntimeError, match=r'generated/ktester/round1 was begun by a version that repaired its files by another '
                                                 r'rule.*--group ktester --force'):
            generator.generate(1)
        assert made == [] and json.loads(said.read_text()) == dict(rule=ktester.TARGETS, targets=3, files=placed, **other)
    write_json(said, dict(rule=ktester.TARGETS, repair=ktester.KTESTER_REPAIR_RULE, targets=3, files=placed))
    # `total` is the last target. Saved by a version that did not record how the test
    # reaches it, or for another way: nothing is generated for the targets before it.
    for made_from in (fingerprint(focal, module),
                      fingerprint(focal, dict(module, reach=dict(loads='tiny-stats', variable='tiny_stats', call='tiny_stats.total')))):
        write_json(record, dict(id='src.stats.total', file=None, calls=[], context=made_from))
        with pytest.raises(RuntimeError, match='rerun generate with --force'):
            generator.generate(1)
        assert made == []
    # Saved for the same way: reused, and only the others are generated.
    write_json(record, dict(id='src.stats.total', file=None, calls=[], context=fingerprint(focal, dict(module, reach=dict(
        loads='tiny-stats', variable='tiny_stats', call='tiny_stats.sum')))))
    generator.generate(1)
    assert made == ['mean', 'spread']
    # `spread` was started for another prompt and has no record yet: nothing is
    # generated either. Started for this prompt, it goes on.
    from test_survival.model.openrouter import OpenRouter
    made.clear()
    ledger = tmp_path/'generated/ktester/round1/runs/src.stats.spread/init/request.json'
    spread = module['functions'][1]
    how = ktester.reach(focal, module, spread, STATS_ACCESS, STATS_EXPOSED)
    request = OpenRouter(generator.config['model']).request(generator.setup(module, spread, how, focal)[-1], generator.request())
    write_json(ledger, dict(request, messages=[dict(role='user', content='the prompt of an earlier version')]))
    with pytest.raises(RuntimeError, match='src.stats.spread were made for another prompt; rerun generate with --force'):
        generator.generate(1)
    assert made == []
    write_json(ledger, request)
    generator.generate(1)
    assert made == ['mean', 'spread']


@pytest.mark.javascript_integration
def test_ktester_targets_are_the_functions_a_name_really_leads_to(tmp_path, monkeypatch):
    if not shutil.which('node'):
        pytest.skip('Node.js is required')
    from test_survival.io import write_json
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.generators import context
    exp = tmp_path/'exp'
    write_json(exp/'results/anchor.json', dict(sha='abc'))
    files = {
        # Declares a private `twice` and exposes the one of another file.
        'src/calc.js': 'function twice(x) { return 3 * x; }\nmodule.exports = require("./other");\n',
        'src/other.js': 'function twice(x) { return 2 * x; }\nexports.twice = twice;\n',
        # The same, and the two functions have the same text.
        'src/same1.js': 'const by = 3;\nfunction scaled(x) { return x * by; }\nmodule.exports = require("./same2");\n',
        'src/same2.js': 'const by = 2;\nfunction scaled(x) { return x * by; }\nexports.scaled = scaled;\n',
        # Two files that the dotted path does not tell apart.
        'src/a.b.js': 'exports.one = function one() { return 1; };\n',
        'src/a/b.js': 'exports.one = function one() { return 11; };\n',
        'src/root.js': 'module.exports = function root(x) { return x; };\n',
        'src/odd.js': 'function half(x) { return x / 2; }\nmodule.exports = {half};\n',
        # The package exposes functions of these names that files outside the scope define.
        'src/shadow.js': 'function outside(x) { return 3 * x; }\nmodule.exports = {};\n',
        'lib/outside.js': 'exports.outside = function outside(x) { return 2 * x; };\n',
        'src/built.js': 'exports.built = function built() { return "source"; };\n',
        'index.js': 'const root = require("./src/root");\nroot["one-half"] = require("./src/odd").half;\n'
                    'root.twice = require("./src/calc").twice;\nroot.scaled = require("./src/same1").scaled;\n'
                    'root.nested = {"a.b": require("./src/a/b").one};\nroot.outside = require("./lib/outside").outside;\n'
                    'root.built = function built() { return "elsewhere"; };\nmodule.exports = root;\n'}
    functions = {'src/calc.js': ['twice'], 'src/other.js': ['twice'], 'src/same1.js': ['scaled'], 'src/same2.js': ['scaled'],
                 'src/a.b.js': ['one'], 'src/a/b.js': ['one'], 'src/root.js': ['root'], 'src/odd.js': ['half'],
                 'src/shadow.js': ['outside'], 'src/built.js': ['built']}
    # What a call of each file's own function returns.
    returns = {'src/other.js': ('(3)', 6), 'src/same2.js': ('(3)', 6), 'src/a.b.js': ('()', 1), 'src/a/b.js': ('()', 11),
               'src/root.js': ('(5)', 5), 'src/odd.js': ('(4)', 2), 'src/built.js': ('()', 'source')}
    write_json(exp/'population/scope.json', dict(classes=[dict(file=f, functions=names) for f, names in functions.items()]))
    for module, package in (('free', {}), ('closed', {'exports': {'.': './index.js'}})):
        root = tmp_path/'checkout'/module
        for folder in ('src/a', 'lib'):
            (root/folder).mkdir(parents=True)
        (root/'package.json').write_text(json.dumps(dict(name='tiny-'+module, version='1.0.0', main='index.js', **package)))
        for file, text in files.items():
            (root/file).write_text(text)
    monkeypatch.setattr(JavaScriptAdapter, 'root', lambda self, index: tmp_path/'checkout'/self.module)
    monkeypatch.setattr(JavaScriptAdapter, 'node', lambda self, *a, **k: {})
    monkeypatch.setattr(JavaScriptAdapter, 'runtime', lambda self: tmp_path/'no-runtime')  # no bundle here

    def targets(module):
        config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm', 'module': module}))
        focal = context.focal(exp, config)
        modules, exposed = context.module_access(exp, config, focal), context.package_access(exp, config, focal)
        found = {}
        for item in focal['modules']:
            for function in item['functions']:
                how = context.reach(focal, item, function, modules.get(item['key']), exposed.get(item['key'], ()))
                if how is not None:
                    found[item['file']] = how
        # What the prompt says is run as a strict CommonJS test would run it, and the
        # call runs the body of the function the scope file defines.
        adapter = JavaScriptAdapter(exp, config)
        folder = adapter.root(0)/'.survival-generated/ktester'
        adapter.link_modules(folder, adapter.root(0), [])
        for file, how in found.items():
            declaration = re.search(r'with `(const [^`]+)`', how['usage']).group(1)
            called = re.search(r'calls the focal function as `([^`]+)`', how['usage']).group(1)
            assert called == how['call'] == how['variable']+how['member']
            arguments, value = returns[file]
            (folder/'said.test.js').write_text(
                "'use strict';\nconst assert = require('assert');\n"+declaration+'\n'
                + f"assert.strictEqual({called}{arguments}, {json.dumps(value)});\nprocess.exit(0);\n")
            run = subprocess.run(['node', str(folder/'said.test.js')], cwd=adapter.root(0), capture_output=True, text=True)
            assert run.returncode == 0, (file, run.stderr)
        keys = {item['file']: item['key'] for item in focal['modules']}
        return keys, {file: (how['holder'], how['call']) for file, how in found.items()}

    keys, found = targets('free')
    # Files that share a dotted path get keys of their own; the others keep theirs.
    assert keys['src/calc.js'] == 'src.calc' and keys['src/a.b.js'] != keys['src/a/b.js']
    assert all(keys[file].startswith('src.a.b-') for file in ('src/a.b.js', 'src/a/b.js'))
    # Every module file loads. `calc.twice` and `same1.scaled` are functions of other files, and
    # shadow.js exposes nothing: those three files have no target.
    assert found == {'src/other.js': ('module', 'other.twice'), 'src/same2.js': ('module', 'same2.scaled'),
                     'src/a.b.js': ('module', 'a_b.one'), 'src/a/b.js': ('module', 'b.one'), 'src/root.js': ('module', 'root'),
                     'src/odd.js': ('module', 'odd.half'), 'src/built.js': ('module', 'built.built')}
    # Only the package loads: its own value, a key that is not an identifier, a nested key with a dot.
    # `twice` and `scaled` belong to the files that define them. `outside` and `built` are defined
    # outside the scope: the files that declare those names have no target.
    keys, found = targets('closed')
    assert found == {'src/other.js': ('package', 'tiny_closed.twice'), 'src/same2.js': ('package', 'tiny_closed.scaled'),
                     'src/a/b.js': ('package', 'tiny_closed.nested["a.b"]'), 'src/root.js': ('package', 'tiny_closed'),
                     'src/odd.js': ('package', 'tiny_closed["one-half"]')}


def test_the_package_paths_are_the_functions_only_a_path_names(tmp_path, monkeypatch):
    if not shutil.which('node'):
        pytest.skip('Node.js is required')
    from test_survival.io import write_json
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.generators import context
    exp = tmp_path/'exp'
    write_json(exp/'results/anchor.json', dict(sha='abc'))
    root = tmp_path/'checkout'
    for folder in ('src', 'lib'):
        (root/folder).mkdir(parents=True)
    source = """'use strict';
const shapes = module.exports = {};
shapes.area = function (w, h) { return w * h; };
shapes._hidden = function () { return 0; };
shapes.make = function (side) {
  const made = {};
  made.grow = function (by) { return side + by; };
  return made;
};
function Box(w) { this.w = w; }
Box.prototype.width = function () { return this.w; };
Box.unit = function () { return new Box(1); };
shapes.Box = Box;
class Circle {
  constructor(r) { this.r = r; }
  area() { return 3 * this.r * this.r; }
  static of(r) { return new Circle(r); }
}
shapes.Circle = Circle;
shapes.small = shapes.make(1);
shapes.big = shapes.make(2);
shapes.zero = new Box(0);
shapes.list = [function () { return 'first'; }];
Object.defineProperty(shapes, 'broken', { enumerable: true, get() { throw new Error('not for reading'); } });
Object.defineProperty(shapes, 'later', { enumerable: true, get() { return Promise.reject(new Error('never')); } });
shapes.self = shapes;
"""
    (root/'src/shapes.js').write_text(source)
    (root/'lib/outside.js').write_text('exports.outside = function () { return 0; };\n')
    (root/'index.js').write_text("module.exports = require('./src/shapes');\nmodule.exports.outside = require('./lib/outside').outside;\n"
                                 "module.exports.join = require('path').join;\n")
    (root/'package.json').write_text(json.dumps(dict(name='tiny-shapes', version='1.0.0', main='index.js')))
    # The scope lists the one function the file declares by name at its top level.
    write_json(exp/'population/scope.json', dict(classes=[dict(file='src/shapes.js', functions=['Box'])]))
    monkeypatch.setattr(JavaScriptAdapter, 'root', lambda self, index: root)
    monkeypatch.setattr(JavaScriptAdapter, 'node', lambda self, *a, **k: {})
    monkeypatch.setattr(JavaScriptAdapter, 'runtime', lambda self: tmp_path/'no-runtime')  # no bundle here
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    focal = context.focal(exp, config)
    module = focal['modules'][0]
    line = {text.strip(): number for number, text in enumerate(source.splitlines(), 1)}
    # The declared function keeps its name; a test loads the module file for it.
    assert context.package_access(exp, config, focal) == {'src.shapes': [dict(name='Box', keys=['Box'])]}
    assert context.reach(focal, module, module['functions'][0], context.module_access(exp, config, focal)['src.shapes'])['call'] == 'shapes.Box'
    # Every other function of the file that a path leads to, once: a function expression on the package and
    # in an array, a static member, a method of a constructor and of a class (under `prototype`, not under the
    # object `zero` that inherits it), the class itself, and the closure `grow` that two objects have, under
    # the shorter path. Not: `_hidden`, the functions of the file outside the scope and of Node, the getters.
    assert context.package_paths(exp, config, focal) == {'src.shapes': [
        dict(keys=['Box', 'prototype', 'width'], line=line['Box.prototype.width = function () { return this.w; };']),
        dict(keys=['Box', 'unit'], line=line['Box.unit = function () { return new Box(1); };']),
        dict(keys=['Circle'], line=line['constructor(r) { this.r = r; }']),   # a class begins where V8 says: its constructor
        dict(keys=['Circle', 'of'], line=line['static of(r) { return new Circle(r); }']),
        dict(keys=['Circle', 'prototype', 'area'], line=line['area() { return 3 * this.r * this.r; }']),
        dict(keys=['area'], line=line['shapes.area = function (w, h) { return w * h; };']),
        dict(keys=['big', 'grow'], line=line['made.grow = function (by) { return side + by; };']),
        dict(keys=['list', '0'], line=line["shapes.list = [function () { return 'first'; }];"]),
        dict(keys=['make'], line=line['shapes.make = function (side) {'])]}
    # What the prompt says of each is run as a test would run it.
    adapter = JavaScriptAdapter(exp, config)
    folder = adapter.root(0)/'.survival-generated/ktester'
    adapter.link_modules(folder, adapter.root(0), [])
    returns = {'Box.prototype.width': '.call({w: 4}) === 4', 'Box.unit': '().w === 1', 'Circle': '.of(2).r === 2', 'Circle.of': '(1).area() === 3',
               'Circle.prototype.area': '.call({r: 1}) === 3', 'area': '(2, 3) === 6', 'big.grow': '(1) === 3', 'list.0': "() === 'first'",
               'make': '(5).grow(1) === 6'}
    for path in context.package_paths(exp, config, focal)['src.shapes']:
        how = context.reach_path(focal, module, path)
        declaration = re.search(r'with `(const [^`]+)`', how['usage']).group(1)
        called = re.search(r'calls the focal function as `([^`]+)`', how['usage']).group(1)
        assert called == how['call'] and f"begins on the line `{source.splitlines()[path['line']-1].strip()}`" in how['usage']
        assert ('It is a method of the objects that `tiny_shapes.'+path['keys'][0]+'` creates' in how['usage']) == ('prototype' in path['keys'])
        (folder/'said.test.js').write_text("'use strict';\nconst assert = require('assert');\n"+declaration+'\n'
                                           + f"assert.ok({called}{returns[context.path_name(path['keys'])]});\nprocess.exit(0);\n")
        run = subprocess.run(['node', str(folder/'said.test.js')], cwd=adapter.root(0), capture_output=True, text=True)
        assert run.returncode == 0, (path, run.stderr)


def test_the_package_gets_a_name_a_test_can_declare(tmp_path, monkeypatch):
    from test_survival.io import read_json, write_json
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.generators import context
    assert [context.binding(name) for name in ('tiny-stats', '@example/module', 'assert', 'it', 'class', '@x/9lives', 'eval')] == [
        'tiny_stats', 'module_', 'assert_', 'it_', 'class_', '_9lives', 'eval_']
    # The names a test already uses are the ones module-access.js keeps a module's name away from.
    listed = re.search(r'const used = new Set\(\[(.*?)\]\);', context.MODULE_ACCESS.read_text(), re.S).group(1)
    assert set(re.findall(r"'([^']+)'", listed)) == context.USED
    if shutil.which('node'):
        # And the names that cannot be declared are the ones Node refuses, as module-access.js asks it.
        asked = sorted(context.UNDECLARABLE | {'async', 'of', 'get', 'set', 'undefined', 'globalThis', 'tiny', 'module_', 'process'})
        refused = json.loads(subprocess.run(['node', '-e', """
const refused = JSON.parse(process.argv[1]).filter((name) => {
  try { new Function('exports', 'require', 'module', '__filename', '__dirname', `'use strict'; const ${name} = 0;`); return false; }
  catch (error) { return true; }
});
console.log(JSON.stringify(refused));""", json.dumps(asked)], capture_output=True, text=True, check=True).stdout)
        # `await` is refused only in an ES module; a test is not given that name either.
        assert set(refused) <= context.UNDECLARABLE and context.UNDECLARABLE-set(refused) <= {'await'}
    # The focal context says the name, and one saved with a name a test cannot declare is built again.
    exp, root = tmp_path/'exp', tmp_path/'checkout'
    (root/'src').mkdir(parents=True)
    (root/'package.json').write_text(json.dumps(dict(name='@example/module', version='1.0.0', main='index.js')))
    (root/'src/x.js').write_text('module.exports = { math: { twice(x) { return 2 * x; } } };\n')
    write_json(exp/'results/anchor.json', dict(sha='abc'))
    write_json(exp/'population/scope.json', dict(classes=[dict(file='src/x.js', functions=[])]))
    monkeypatch.setattr(JavaScriptAdapter, 'root', lambda self, index: root)
    monkeypatch.setattr(JavaScriptAdapter, 'node', lambda self, *a, **k: {})
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    focal = context.focal(exp, config)
    assert (focal['package'], focal['variable']) == ('@example/module', 'module_')
    write_json(exp/'population/js-focal.json', dict(focal, variable='module'))
    assert context.focal(exp, config)['variable'] == 'module_' and read_json(exp/'population/js-focal.json')['variable'] == 'module_'
    how = context.reach_path(focal, focal['modules'][0], dict(keys=['math', 'twice'], line=1))
    assert "with `const module_ = require('@example/module');` and calls the focal function as `module_.math.twice`" in how['usage']


def test_a_package_that_was_not_explored_to_the_end_gives_no_targets_to_keep(tmp_path, monkeypatch):
    pytest.importorskip('tree_sitter_javascript')
    from test_survival.io import read_json, write_json
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.generators import context
    exp, root = tmp_path/'exp', tmp_path/'checkout'
    (root/'src').mkdir(parents=True)
    (root/'package.json').write_text(json.dumps(dict(name='tiny', version='1.0.0', main='index.js')))
    (root/'src/x.js').write_text('function twice(x) { return 2 * x; }\nmodule.exports = { twice };\n')
    write_json(exp/'results/anchor.json', dict(sha='abc'))
    write_json(exp/'population/scope.json', dict(classes=[dict(file='src/x.js', functions=['twice'])]))
    monkeypatch.setattr(JavaScriptAdapter, 'root', lambda self, index: root)
    monkeypatch.setattr(JavaScriptAdapter, 'node', lambda self, *a, **k: {})
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    focal = context.focal(exp, config)
    twice = dict(keys=['twice'], own=True, name='twice', id=0, files=[0], line=1, place=0, placed=True, site=0, declared='twice')
    answers, asked = {}, []

    def prober(exp, config):
        def ask(helper, *arguments):
            asked.append(helper.name)
            return answers.get(helper.name)
        return root, ask

    monkeypatch.setattr(context, 'prober', prober)
    saved = exp/'population/js-module-access.json'
    # The helper was stopped or ended on the way: there is no answer. That is not a package without functions.
    with pytest.raises(context.Unexplored, match=r'package tiny exposes could not be listed.*runner.timeouts.compile \(300 s\).*Rerun generate'):
        context.package_access(exp, config, focal)
    # What the modules answered is kept and serves the generators that ask for nothing else; the package's part is not there.
    assert context.module_access(exp, config, focal) == {} and 'package' not in read_json(saved) and 'paths' not in read_json(saved)
    # So is an answer that is not what the helper writes: a walk that says nothing of the package, an entry that lacks a part.
    for answer in (dict(functions=[twice]), dict(loaded=True), dict(loaded=True, functions=[{k: v for k, v in twice.items() if k != 'site'}]),
                   dict(loaded='yes', functions=[]), []):
        answers['package-access.js'] = answer
        for ask in (context.package_access, context.package_paths):
            with pytest.raises(context.Unexplored):
                ask(exp, config, focal)
        assert 'package' not in read_json(saved)
    # Every one of those runs explored again, and none asked the modules again.
    assert asked.count('package-access.js') == 11 and asked.count('module-access.js') == 1
    # Explored to the end: the answer is kept, and nothing is asked again.
    answers['package-access.js'] = dict(loaded=True, functions=[twice])
    assert context.package_access(exp, config, focal) == {'src.x': [dict(name='twice', keys=['twice'])]}
    answers['package-access.js'] = None
    assert context.package_access(exp, config, focal) == {'src.x': [dict(name='twice', keys=['twice'])]}
    assert context.package_paths(exp, config, focal) == {} and asked.count('package-access.js') == 12
    # A package that does not load from a test's folder has said so: no function is reached through it, and that is kept.
    saved.unlink()
    answers['package-access.js'] = dict(loaded=False)
    assert context.package_access(exp, config, focal) == {} and context.package_paths(exp, config, focal) == {}
    assert read_json(saved)['package'] == {} and asked.count('package-access.js') == 13

    # KTester stops before it chooses a target or saves a round.
    from test_survival.js.generators import ktester
    saved.unlink()
    answers['package-access.js'] = None
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'},
                                 generators=[{'name': 'ktester', 'method': 'ktester', 'impl': 'native'}]))
    monkeypatch.setenv('OPENROUTER_API_KEY', 'stub')
    monkeypatch.setattr(ktester.KTesterJavaScript, 'process', lambda *a: pytest.fail('a target was generated'))
    with pytest.raises(context.Unexplored):
        ktester.KTesterJavaScript(exp, config, config['generators'][0]).generate(1)
    assert not list((exp/'generated').rglob('*.json')) and 'package' not in read_json(saved)


def test_package_exploration_that_runs_out_of_time_is_not_an_empty_package(tmp_path, monkeypatch):
    if not shutil.which('node'):
        pytest.skip('Node.js is required')
    from test_survival.io import read_json, write_json
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.generators import context
    exp, root = tmp_path/'exp', tmp_path/'checkout'
    (root/'src').mkdir(parents=True)
    # Only the package loads. It exposes `twice` and, three keys deep, a getter that does not return while the file `slow` is there.
    (root/'package.json').write_text(json.dumps(dict(name='tiny', version='1.0.0', main='index.js', exports={'.': './index.js'})))
    (root/'src/x.js').write_text("""function twice(x) { return 2 * x; }
const deep = { more: {} };
Object.defineProperty(deep.more, 'slow', { enumerable: true, get() {
  while (require('fs').existsSync(require('path').join(__dirname, '..', 'slow'))) { /* busy */ }
  return 1;
} });
module.exports = { twice, deep };
""")
    (root/'index.js').write_text("if (require('fs').existsSync(require('path').join(__dirname, 'broken'))) throw new Error('not today');\n"
                                 "module.exports = require('./src/x.js');\n")
    write_json(exp/'results/anchor.json', dict(sha='abc'))
    write_json(exp/'population/scope.json', dict(classes=[dict(file='src/x.js', functions=['twice'])]))
    monkeypatch.setattr(JavaScriptAdapter, 'root', lambda self, index: root)
    monkeypatch.setattr(JavaScriptAdapter, 'node', lambda self, *a, **k: {})
    monkeypatch.setattr(JavaScriptAdapter, 'runtime', lambda self: tmp_path/'no-runtime')  # no bundle here
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'},
                                 runner={'timeouts': {'compile': 5}}))
    focal = context.focal(exp, config)
    saved = exp/'population/js-module-access.json'
    (root/'slow').write_text('')
    with pytest.raises(context.Unexplored, match=r'runner.timeouts.compile \(5 s\)'):
        context.package_access(exp, config, focal)
    assert 'package' not in read_json(saved)
    # The getter answers again: the same run explores, finds the function and keeps that.
    (root/'slow').unlink()
    assert context.package_access(exp, config, focal) == {'src.x': [dict(name='twice', keys=['twice'])]}
    assert read_json(saved)['package'] == {'src.x': [dict(name='twice', keys=['twice'])]}
    # A package that throws when it is loaded says that it does not load: nothing is reached through it.
    saved.unlink()
    (root/'broken').write_text('')
    assert context.package_access(exp, config, focal) == {} and read_json(saved)['package'] == {}


@pytest.mark.javascript_integration
def test_ktester_generates_for_a_long_path_and_a_package_named_module(tmp_path, monkeypatch):
    pytest.importorskip('tree_sitter_javascript')
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival import config as cfg, pipeline
    from test_survival.io import read_json
    from test_survival.js.generators import ktester
    from test_survival.model import openrouter
    repo = tmp_path/'repo'
    folder, key = 'src/lib/'+'l'*112, 'a'*119
    (repo/folder).mkdir(parents=True)
    (repo/'test').mkdir()
    (repo/'package.json').write_text(json.dumps(dict(PACKAGE, name='@example/module')))
    # A declared function, and a method that only a long path names, in a file with a long path of its own.
    (repo/folder/'calc.js').write_text('function twice(x) {\n  return 2 * x;\n}\n'
                                       f"module.exports = {{ twice, {key}: {{ go(x) {{ return 3 * x; }} }} }};\n")
    (repo/'index.js').write_text(f'module.exports = require("./{folder}/calc.js");\n')
    (repo/'test/twice.test.js').write_text('const assert = require("assert");\nconst calc = require("../index.js");\n'
                                           'describe("twice", function () { it("doubles", function () { assert.strictEqual(calc.twice(2), 4); }); });\n')
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
    subprocess.run(['git', '-C', str(repo), 'add', '-A'], check=True)
    subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 't'], check=True)
    subprocess.run(['git', '-C', str(repo), 'tag', 'v1'], check=True)
    exp = tmp_path/'exp'
    exp.mkdir()
    (exp/'experiment.yaml').write_text(json.dumps({
        'name': 'long', 'project': {'repo': str(repo), 'language': 'javascript', 'build': 'npm'}, 'anchor': 'v1', 'range': {'branch': 'main'},
        'javascript': {'dev_runner': 'mocha', 'import_rewrite': {'../index.js': '@example/module'}},
        'scope': {'rule': 'explicit', 'classes': [folder+'/calc.js']}, 'survival': {'execution': 'batch'},
        'coverage': {'universe': 'production'},
        'generators': [{'name': 'ktester', 'method': 'ktester', 'impl': 'native', 'params': {'fix_tries': 2}}]}))
    monkeypatch.setenv('OPENROUTER_API_KEY', 'no-call-is-made-0f3a')  # KTester's prompts hold the word a shorter stand-in would be
    prompts = []

    def fake_send(self, directory, body, prompt, key):
        # The model does what the prompt says: it declares the code under test and calls the focal function as told.
        prompts.append((directory.parent.name, directory.name))
        if directory.name.startswith('cases-'):
            text = '```json\n[{"group": "plain", "cases": [{"input": [2], "expected": "a number"}]}]\n```'
        else:
            declaration = re.search(r'with `(const [^`]+)`', prompt).group(1)
            called = re.search(r'calls the focal function as `([^`]+)`', prompt).group(1)
            text = ("```javascript\nconst assert = require('assert');\n"+declaration+"\ndescribe('told', function () {\n"
                    f"  it('{directory.name} doubles or triples', function () {{ assert.ok([4, 6].includes({called}(2))); }});\n}});\n```")
        (directory/'response.md').write_text(text)
        return dict(status='ok', http_status=200), text

    monkeypatch.setattr(openrouter.OpenRouter, '_send', fake_send)
    assert pipeline.run(exp, cfg.load(exp), until='generate', no_panel=True, no_progress=True)[-1] == 'generate'
    records = read_json(exp/'generated/ktester/round1/generation.json')
    assert sorted(record['function'] for record in records) == [key+'.go', 'twice']
    for record in records:
        # The id fits wherever it is part of a file name, and the file loaded and passed at t as it was first written.
        assert len(record['id'].encode()) <= ktester.ID_BYTES and len(Path(record['file']).name.encode()) <= 200
        assert record['status'] == 'ok' and record['integrated_tests'] >= 1 and record['repair'][0] == dict(flag='pass', passrate=1.0)
        assert (exp/'generated/ktester/round1/runs'/record['id']).is_dir()
        assert (exp/'generated/ktester/round1/records'/(record['id']+'.json')).is_file()
    by_path, = [record for record in records if record['function'] != 'twice']
    assert by_path['reach'] == dict(holder='package', loads='@example/module', call=f'module_.{key}.go')
    assert "const module_ = require('@example/module');" in (exp/by_path['file']).read_text()
    # Five calls a target and no repair.
    assert len(prompts) == 10 and not [step for _, step in prompts if step.startswith('repair')]
    frozen = read_json(exp/'results/frozen-denominators.json')
    assert len(frozen['ktester']) >= 2 and len({row['id'].split('::')[0] for row in frozen['ktester']}) == 2


@pytest.mark.parametrize('width', [51, 52])
def test_ktester_goes_on_with_a_round_of_the_version_before_only_under_the_same_files(tmp_path, monkeypatch, width):
    # Two methods whose names differ in case only, with ids of 180 bytes (the version before named them as this
    # one does) and of 181 (it cut both ids to digests and left their test files `Go` and `go`, which this one
    # tells apart). Its round, saved with its real model calls and stopped before its tests were counted, goes
    # on here only where the ids and files are the same; otherwise nothing is sent beside it.
    pytest.importorskip('tree_sitter_javascript')
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival import config as cfg, pipeline
    from test_survival.io import read_json, write_json
    from test_survival.js.generators import context, ktester
    from test_survival.js.stages import generate
    from test_survival.model import openrouter
    repo = tmp_path/'repo'
    folder, key = 'src/lib/'+'l'*112, 'a'*width
    (repo/folder).mkdir(parents=True)
    (repo/'test').mkdir()
    (repo/'package.json').write_text(json.dumps(dict(PACKAGE, name='tiny-calc')))
    (repo/folder/'calc.js').write_text(f"module.exports = {{ {key}: {{ Go(x) {{ return 3 * x; }}, go(x) {{ return 2 * x; }} }} }};\n")
    (repo/'index.js').write_text(f'module.exports = require("./{folder}/calc.js");\n')
    (repo/'test/go.test.js').write_text('const assert = require("assert");\nconst calc = require("../index.js");\n'
                                        f'describe("go", function () {{ it("doubles", function () {{ assert.strictEqual(calc.{key}.go(2), 4); }}); }});\n')
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
    subprocess.run(['git', '-C', str(repo), 'add', '-A'], check=True)
    subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 't'], check=True)
    subprocess.run(['git', '-C', str(repo), 'tag', 'v1'], check=True)
    exp = tmp_path/'exp'
    exp.mkdir()
    (exp/'experiment.yaml').write_text(json.dumps({
        'name': 'upgrade', 'project': {'repo': str(repo), 'language': 'javascript', 'build': 'npm'}, 'anchor': 'v1', 'range': {'branch': 'main'},
        'javascript': {'dev_runner': 'mocha', 'import_rewrite': {'../index.js': 'tiny-calc'}},
        'scope': {'rule': 'explicit', 'classes': [folder+'/calc.js']}, 'survival': {'execution': 'batch'},
        'coverage': {'universe': 'production'},
        'generators': [{'name': 'ktester', 'method': 'ktester', 'impl': 'native', 'params': {'fix_tries': 2, 'workers': 1}}]}))
    monkeypatch.setenv('OPENROUTER_API_KEY', 'no-call-is-made-0f3a')
    sent = []

    def fake_send(self, directory, body, prompt, key):
        sent.append((directory.parent.name, directory.name))
        if directory.name.startswith('cases-'):
            text = '```json\n[{"group": "plain", "cases": [{"input": [2], "expected": "a number"}]}]\n```'
        else:
            declaration = re.search(r'with `(const [^`]+)`', prompt).group(1)
            called = re.search(r'calls the focal function as `([^`]+)`', prompt).group(1)
            text = ("```javascript\nconst assert = require('assert');\n"+declaration+"\ndescribe('told', function () {\n"
                    f"  it('{directory.name} doubles or triples', function () {{ assert.ok([4, 6].includes({called}(2))); }});\n}});\n```")
        (directory/'response.md').write_text(text)
        return dict(status='ok', http_status=200), text

    def before(targets):
        # As the version before named its targets: only their ids were kept apart.
        taken, found = set(), []
        for module, name, keys in targets:
            stem, length = context.path_name(keys), 8
            while ktester.stored(ktester.fitted(f'{module}.{stem}')) in taken:
                stem, length = context.digested(keys, length), length+4
            taken.add(ktester.stored(ktester.fitted(f'{module}.{stem}')))
            found.append((stem, ktester.fitted(f'{module}.{stem}')))
        return found

    def stopped(*arguments, **named):
        raise RuntimeError('stopped before the tests of the round were counted')

    monkeypatch.setattr(openrouter.OpenRouter, '_send', fake_send)
    now, count = ktester.identified, generate.count_round
    monkeypatch.setattr(ktester, 'identified', before)
    monkeypatch.setattr(generate, 'count_round', stopped)
    with pytest.raises(RuntimeError, match='stopped before the tests of the round were counted'):
        pipeline.run(exp, cfg.load(exp), until='generate', no_panel=True, no_progress=True)
    monkeypatch.setattr(ktester, 'identified', now)
    monkeypatch.setattr(generate, 'count_round', count)
    directory = exp/'generated/ktester/round1'
    # That version said the rule when the round ended, and not the files. (It said no repair rule either, and its
    # rounds are not kept for that: the rule is written here for what this test is about, how the targets are named.)
    write_json(directory/'targets.json', dict(rule=ktester.TARGETS, repair=ktester.KTESTER_REPAIR_RULE, targets=2))
    saved = read_json(directory/'generation.json')
    assert len(sent) == 10 and [record['function'] for record in saved] == [key+'.Go', key+'.go']
    assert not (exp/'generated/ktester/rounds.json').exists()

    def kept():
        return {path.relative_to(directory).as_posix(): path.read_text()
                for part in ('runs', 'records', 'sources') for path in sorted((directory/part).rglob('*')) if path.is_file()}

    was = kept()
    sent.clear()
    if width == 51:
        assert Path(saved[0]['file']).name == key+'.Go.test.js' and re.fullmatch(key+r'\.go-[0-9a-f]{8}\.test\.js', Path(saved[1]['file']).name)
        assert pipeline.run(exp, cfg.load(exp), until='generate', no_panel=True, no_progress=True)[-1] == 'generate'
        # Nothing was asked again, the records and files are the saved ones, and the round now says its files.
        assert sent == [] and kept() == was and read_json(directory/'generation.json') == saved
        assert read_json(directory/'targets.json')['files'] == {
            record['id']: Path(record['file']).relative_to('generated/ktester/round1').as_posix() for record in saved}
    else:
        assert [Path(record['file']).name for record in saved] == [key+'.Go.test.js', key+'.go.test.js']
        for _ in range(2):
            with pytest.raises(RuntimeError, match=r'generated/ktester/round1.*another rule.*--group ktester --force'):
                pipeline.run(exp, cfg.load(exp), until='generate', no_panel=True, no_progress=True)
            # Nothing was asked, and nothing of the round was touched.
            assert sent == [] and kept() == was and read_json(directory/'targets.json') == dict(rule=ktester.TARGETS, repair=ktester.KTESTER_REPAIR_RULE, targets=2)
        # Nor is such a round kept beside another group's once it has ended.
        assert ktester.other_rule(exp, dict(name='ktester')) == [directory/'generation.json']
        assert pipeline.run(exp, cfg.load(exp), stage='generate', group='ktester', force=True, no_panel=True, no_progress=True)[-1] == 'generate'
        assert len(sent) == 10
    # Either way each method has a test file of its own that calls it, also for a file system that does not tell
    # case apart, and both are counted.
    records = read_json(directory/'generation.json')
    files = [exp/record['file'] for record in records]
    assert len({str(file).casefold() for file in files}) == 2 and all(record['status'] == 'ok' for record in records)
    assert [re.findall(r'\.(Go|go)\(2\)', file.read_text())[0] for file in files] == ['Go', 'go']
    assert all(len(set(re.findall(r'\.(Go|go)\(2\)', file.read_text()))) == 1 for file in files)
    frozen = read_json(exp/'results/frozen-denominators.json')
    assert len({row['id'].split('::')[0] for row in frozen['ktester']}) == 2


@pytest.mark.javascript_integration
def test_ktester_tells_the_functions_of_a_file_apart_by_where_they_begin(tmp_path, monkeypatch):
    pytest.importorskip('tree_sitter_javascript')
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.io import read_json, write_json
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.generators import context, ktester
    exp = tmp_path/'exp'
    write_json(exp/'results/anchor.json', dict(sha='abc'))
    files = {
        # A declared function and a method of the same name: two functions, the method has only its path.
        'src/calc.js': 'function calc(x) { return 2 * x; }\nmodule.exports = { calc, nested: { calc(x) { return 3 * x; } } };\n',
        # One function under two keys: one target, under the name the scope lists it by.
        'src/alias.js': '\ufeffexports.first = function (x) { return 2 * x; };\nexports.second = exports.first;\n',
        # The scope lists `pick` for two functions. The name tests the one a test gets under it; the other has its path.
        'src/twice.js': 'function pick() { return 1; }\nexports.pick = function () { return 2; };\nexports.other = pick;\n',
        # The declared `calc` is exposed nowhere; the method that is has that name too and is not it.
        'src/hidden.js': 'function calc() { return 1; }\nmodule.exports = { deep: { calc() { return calc() + 1; } } };\n',
        # A bound function is the function it binds, and an arrow function is where it begins.
        'src/bound.js': 'function plus(x) { return this.by + x; }\nconst half = async (x) =>\n  x / 2;\n'
                        'module.exports = { add: plus.bind({ by: 1 }), half };\n',
        'index.js': "module.exports = { calc: require('./src/calc'), alias: require('./src/alias'), twice: require('./src/twice'),\n"
                    "  hidden: require('./src/hidden'), bound: require('./src/bound') };\n"}
    # As the scope lists them (runtime/statements.js, `functions`): a name once for every function it is declared for.
    functions = {'src/calc.js': ['calc'], 'src/alias.js': ['first'], 'src/twice.js': ['pick', 'pick'], 'src/hidden.js': ['calc'],
                 'src/bound.js': ['plus', 'half']}
    write_json(exp/'population/scope.json', dict(classes=[dict(file=f, functions=names) for f, names in functions.items()]))
    for module, package in (('free', {}), ('closed', {'exports': {'.': './index.js'}})):
        root = tmp_path/'checkout'/module
        (root/'src').mkdir(parents=True)
        (root/'package.json').write_text(json.dumps(dict(name='tiny-'+module, version='1.0.0', main='index.js', **package)))
        for file, text in files.items():
            (root/file).write_text(text)
    monkeypatch.setattr(JavaScriptAdapter, 'root', lambda self, index: tmp_path/'checkout'/self.module)
    monkeypatch.setattr(JavaScriptAdapter, 'node', lambda self, *a, **k: {})
    monkeypatch.setenv('OPENROUTER_API_KEY', 'stub')
    made = []

    def record(self, directory, context, made_from, module, function, how):
        made.append((module['file'], function['name'], how))
        return dict(id=function['ident'], file=None, calls=[])

    monkeypatch.setattr(ktester.KTesterJavaScript, 'process', record)
    # What a call of each target returns: the body of the function it is said to test.
    returns = {('src/calc.js', 'calc'): ('(3)', 6), ('src/calc.js', 'calc.nested.calc'): ('(3)', 9), ('src/alias.js', 'first'): ('(3)', 6),
               ('src/twice.js', 'pick'): ('()', 2), ('src/twice.js', 'twice.other'): ('()', 1),
               ('src/hidden.js', 'hidden.deep.calc'): ('()', 2), ('src/bound.js', 'plus'): ('(2)', 3)}

    def targets(module):
        config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm', 'module': module},
                                     generators=[{'name': 'ktester', 'method': 'ktester', 'impl': 'native'}]))
        made.clear()
        ktester.KTesterJavaScript(exp, config, config['generators'][0]).generate(1)
        ids = [record['id'] for record in read_json(exp/'generated/ktester/round1/generation.json')]
        assert len(set(ids)) == len(ids) == len(made)
        shutil.rmtree(exp/'generated')
        adapter = JavaScriptAdapter(exp, config)
        folder = adapter.root(0)/'.survival-generated/ktester'
        adapter.link_modules(folder, adapter.root(0), [])
        found = {}
        for file, name, how in made:
            assert (file, name) not in found
            found[file, name] = (how['holder'], how['call'])
            if (file, name) not in returns:
                continue
            declaration = re.search(r'with `(const [^`]+)`', how['usage']).group(1)
            arguments, value = returns[file, name]
            (folder/'said.test.js').write_text("'use strict';\nconst assert = require('assert');\n"+declaration+'\n'
                                               + f"assert.strictEqual({how['call']}{arguments}, {json.dumps(value)});\nprocess.exit(0);\n")
            run = subprocess.run(['node', str(folder/'said.test.js')], cwd=adapter.root(0), capture_output=True, text=True)
            assert run.returncode == 0, (file, name, run.stderr)
        return found

    # Where a test can load the module files: the listed functions through their files, the others through the package.
    assert targets('free') == {
        ('src/calc.js', 'calc'): ('module', 'calc.calc'), ('src/calc.js', 'calc.nested.calc'): ('package', 'tiny_free.calc.nested.calc'),
        ('src/alias.js', 'first'): ('module', 'alias.first'),
        ('src/twice.js', 'pick'): ('module', 'twice.pick'), ('src/twice.js', 'twice.other'): ('package', 'tiny_free.twice.other'),
        ('src/hidden.js', 'hidden.deep.calc'): ('package', 'tiny_free.hidden.deep.calc'),
        ('src/bound.js', 'plus'): ('module', 'bound.add'), ('src/bound.js', 'half'): ('module', 'bound.half')}
    # Where only the package loads: the same functions, each once.
    assert targets('closed') == {
        ('src/calc.js', 'calc'): ('package', 'tiny_closed.calc.calc'), ('src/calc.js', 'calc.nested.calc'): ('package', 'tiny_closed.calc.nested.calc'),
        ('src/alias.js', 'first'): ('package', 'tiny_closed.alias.first'),
        ('src/twice.js', 'pick'): ('package', 'tiny_closed.twice.pick'), ('src/twice.js', 'twice.other'): ('package', 'tiny_closed.twice.other'),
        ('src/hidden.js', 'hidden.deep.calc'): ('package', 'tiny_closed.hidden.deep.calc'),
        ('src/bound.js', 'plus'): ('package', 'tiny_closed.bound.add'), ('src/bound.js', 'half'): ('package', 'tiny_closed.bound.half')}


@pytest.mark.javascript_integration
def test_ktester_reaches_built_code_through_its_source_map(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.io import write_json
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.generators import context
    exp = tmp_path/'exp'
    write_json(exp/'results/anchor.json', dict(sha='abc'))
    root = tmp_path/'checkout'
    for folder in ('src', 'dist'):
        (root/folder).mkdir(parents=True)
    # ES module sources that a test cannot require, and the bundle the package exposes.
    sources = {'src/built.js': 'export function built() { return 1; }\n', 'src/second.js': 'export function second() { return 2; }\n',
               'src/loose.js': 'export function loose() { return 3; }\n'}
    for file, text in sources.items():
        (root/file).write_text(text)
    (root/'package.json').write_text(json.dumps(dict(name='tiny-built', version='1.0.0', main='dist/index.js', exports={'.': './dist/index.js'})))
    (root/'dist/index.js').write_text('function built() { return 1; }\nfunction second() { return 2; }\n'
                                      'function loose() { return 3; }\nmodule.exports = { built, second, loose };\n'
                                      '//# sourceMappingURL=index.js.map\n')
    write_json(exp/'population/scope.json', dict(classes=[dict(file=f, functions=[f[4:-3]]) for f in sources]))
    monkeypatch.setattr(JavaScriptAdapter, 'root', lambda self, index: root)
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    runtime = JavaScriptAdapter(exp, config).runtime()
    # The map names a source for the first two functions and none for the third.
    subprocess.run(['node', '-e', """
const { SourceMapGenerator } = require(process.argv[1] + '/node_modules/source-map-js');
const map = new SourceMapGenerator({ file: 'index.js' });
map.addMapping({ generated: { line: 1, column: 0 }, original: { line: 1, column: 7 }, source: '../src/built.js' });
map.addMapping({ generated: { line: 2, column: 0 }, original: { line: 1, column: 7 }, source: '../src/second.js' });
map.addMapping({ generated: { line: 3, column: 0 } });
require('fs').writeFileSync(process.argv[2], map.toString());
""", str(runtime), str(root/'dist/index.js.map')], check=True)
    focal = context.focal(exp, config)
    assert context.module_access(exp, config, focal) == {}
    assert context.package_access(exp, config, focal) == {'src.built': [dict(name='built', keys=['built'])],
                                                          'src.second': [dict(name='second', keys=['second'])]}
    # The same holds for the functions testpilot2 explores in the bundle.
    write_json(tmp_path/'api.json', [dict(accessPath='tiny-built.'+name, descriptor=dict(implementation=f'function {name}() {{ return {number}; }}'))
                                     for number, name in enumerate(('built', 'second', 'loose'), 1)])
    assert context.explored_access(exp, config, focal, tmp_path/'api.json') == {'tiny-built.built': 'src/built.js',
                                                                                 'tiny-built.second': 'src/second.js'}


@pytest.mark.javascript_integration
def test_testpilot_targets_are_the_explored_functions_a_scope_file_defines(tmp_path, monkeypatch):
    if not shutil.which('node'):
        pytest.skip('Node.js is required')
    from test_survival.io import write_json
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.generators import context
    same = 'function scaled(x) { return x * by; }'
    packages = {
        'api': (dict(name='tiny-api', version='1.0.0', main='index.js'), {
            'src/calc.js': 'function add(a, b) { return a + b; }\n'
                           'class Counter {\n  constructor() { this.n = 0; }\n  step() { return ++this.n; }\n'
                           '  static start() { return new Counter(); }\n}\nmodule.exports = { add, Counter };\n',
            # No top-level function: the rule object holds the only one.
            'src/rules/no-x.js': 'module.exports = { meta: {}, create(context) { return {}; } };\n',
            'src/chosen.js': "module.exports = function chosen() { return 'default'; };\n",
            'src/inner.js': f'const by = 2;\nexports.twice = function twice(x) {{ return 2 * x; }};\nexports.scaled = {same};\n',
            'lib/outside.js': 'const by = 3;\nexports.outside = function outside() {};\n'
                              f'exports.twice = function twice(x) {{ return 3 * x; }};\nexports.scaled = {same};\n',
            'index.js': "const { EventEmitter } = require('events');\nconst calc = require('./src/calc');\n"
                        "const inner = require('./src/inner');\nconst outside = require('./lib/outside');\n"
                        'class Emitter extends EventEmitter {}\n'
                        "module.exports = {\n  add: calc.add,\n  Counter: calc.Counter,\n  rules: { 'no-x': require('./src/rules/no-x') },\n"
                        '  list: [inner.twice],\n  outside: outside.outside,\n  twice: outside.twice,\n  scaled: inner.scaled,\n  Emitter,\n'
                        "  default: Object.assign(require('./src/chosen'), { twice: inner.twice, scaled: outside.scaled }),\n};\n"},
            ['src/calc.js', 'src/rules/no-x.js', 'src/chosen.js', 'src/inner.js']),
        # A test loads the package by its name and gets src/in.js; its folder, which testpilot2
        # loads to explore the package and to run a candidate test, leads to lib/out.js.
        'map': (dict(name='tiny-map', version='1.0.0', main='index.js', exports={'.': './src/in.js'}), {
            'src/in.js': 'const by = 2;\nexports.f = function f(x) { return x * 2; };\nexports.g = function g(x) { return x + 1; };\n'
                         'exports.h = function h(x) { return x * by; };\nexports.shared = function shared(x) { return x - 1; };\n'
                         'exports.make = function make(by) { return function made(x) { return x * by; }; };\nexports.made = exports.make(2);\n',
            'lib/out.js': 'const by = 3;\nexports.f = function f(x) { return x * 3; };\nexports.g = function g(x) { return x + 1; };\n'
                          "exports.h = function h(x) { return x * by; };\nexports.shared = require('../src/in').shared;\n"
                          "exports.made = require('../src/in').make(3);\n",
            'index.js': "module.exports = require('./lib/out');\n"},
            ['src/in.js'])}
    for module, (package, files, scope) in packages.items():
        root = tmp_path/'checkout'/module
        for file, text in files.items():
            (root/file).parent.mkdir(parents=True, exist_ok=True)
            (root/file).write_text(text)
        (root/'package.json').write_text(json.dumps(package))
        write_json(tmp_path/module/'results/anchor.json', dict(sha='abc'))
        write_json(tmp_path/module/'population/scope.json', dict(classes=[dict(file=file, functions=[]) for file in scope]))
    monkeypatch.setattr(JavaScriptAdapter, 'root', lambda self, index: tmp_path/'checkout'/self.module)
    monkeypatch.setattr(JavaScriptAdapter, 'node', lambda self, *a, **k: {})
    monkeypatch.setattr(JavaScriptAdapter, 'runtime', lambda self: tmp_path/'no-runtime')  # no bundle here

    def defined(module, listed):
        # An API file as testpilot2 writes it: it loads the package by its folder and gives each
        # function's access path and source text. `listed` names the function it listed for a path.
        exp, root = tmp_path/module, tmp_path/'checkout'/module
        config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm', 'module': module}))
        subprocess.run(['node', '-e', """
const pkg = require(process.argv[1]);
const listed = JSON.parse(process.argv[2]);
const api = Object.entries(listed).map(([accessPath, expression]) => ({
  accessPath, packageName: accessPath.split('.')[0],
  descriptor: { type: 'function', implementation: Function.prototype.toString.call(new Function('pkg', 'return ' + expression)(pkg)) } }));
require('fs').writeFileSync(process.argv[3], JSON.stringify(api));
""", str(root), json.dumps(listed), str(tmp_path/'api.json')], check=True)
        return context.explored_access(exp, config, context.focal(exp, config), tmp_path/'api.json')

    # A function, a class, its method and its static method, a function of a nested object
    # under a key that is no identifier, and an element of an array: each belongs to the file
    # that defines it. testpilot2 leaves a `default` at the root out of the path.
    assert defined('api', {
        'tiny-api': 'pkg.default', 'tiny-api.add': 'pkg.add', 'tiny-api.Counter': 'pkg.Counter',
        'tiny-api.Counter.prototype.step': 'pkg.Counter.prototype.step', 'tiny-api.Counter.start': 'pkg.Counter.start',
        "tiny-api.rules['no-x'].create": "pkg.rules['no-x'].create", 'tiny-api.list[0]': 'pkg.list[0]',
        # Defined outside the scope: another folder, the entry point, Node itself.
        'tiny-api.outside': 'pkg.outside', 'tiny-api.Emitter': 'pkg.Emitter', 'tiny-api.Emitter.prototype.on': 'pkg.Emitter.prototype.on',
        # No such property, not a path testpilot2 writes, another package.
        'tiny-api.gone': 'pkg.add', 'tiny-api.add!': 'pkg.add', 'other.add': 'pkg.add'}) == {
        'tiny-api': 'src/chosen.js', 'tiny-api.add': 'src/calc.js', 'tiny-api.Counter': 'src/calc.js',
        'tiny-api.Counter.prototype.step': 'src/calc.js', 'tiny-api.Counter.start': 'src/calc.js',
        "tiny-api.rules['no-x'].create": 'src/rules/no-x.js', 'tiny-api.list[0]': 'src/inner.js'}
    # `tiny-api.twice` names the package's own property and the one of its `default`: the
    # function testpilot2 listed is the one with the listed source text.
    assert defined('api', {'tiny-api.twice': 'pkg.default.twice'}) == {'tiny-api.twice': 'src/inner.js'}
    assert defined('api', {'tiny-api.twice': 'pkg.twice'}) == {}
    # `tiny-api.scaled` names two functions of the same text from two files, whichever was listed: no target.
    assert defined('api', {'tiny-api.scaled': 'pkg.scaled'}) == {}
    assert defined('api', {'tiny-api.scaled': 'pkg.default.scaled'}) == {}
    # What testpilot2 listed for `tiny-map.f` is not what a test reaches by that path: no target.
    # `g` and `h` have the same text in both files, but testpilot2 ran the one outside the scope
    # (`h` gives 9 there and 6 in a test): no target either. `made` is defined once, in the scope
    # file, and made twice (9 and 6 again): no target. `shared` is one function on both sides.
    assert defined('map', {'tiny-map.f': 'pkg.f', 'tiny-map.g': 'pkg.g', 'tiny-map.h': 'pkg.h', 'tiny-map.made': 'pkg.made',
                           'tiny-map.shared': 'pkg.shared'}) == {'tiny-map.shared': 'src/in.js'}
    # A package that does not load from a test's folder has no answer.
    (tmp_path/'checkout/map/package.json').write_text(json.dumps(dict(packages['map'][0], exports={'.': './src/gone.js'})))
    assert defined('map', {'tiny-map.shared': 'pkg.shared'}) is None


def test_testpilot_generates_for_the_functions_scope_files_define(tmp_path, monkeypatch):
    from test_survival.io import read_json, write_json
    from test_survival.js.adapter import JavaScriptAdapter, JavaScriptError
    from test_survival.js.generators import testpilot
    exp, root = tmp_path/'exp', tmp_path/'checkout'
    (root/'src').mkdir(parents=True)
    (root/'package.json').write_text(json.dumps(dict(name='tiny', version='1.0.0', main='src/m.js')))
    (root/'src/m.js').write_text('class Box { open() { return 1; } }\nmodule.exports = { Box };\n')
    write_json(exp/'results/anchor.json', dict(sha='abc'))
    write_json(exp/'population/scope.json', dict(classes=[dict(file='src/m.js', functions=[])]))
    monkeypatch.setattr(JavaScriptAdapter, 'root', lambda self, index: root)
    monkeypatch.setattr(JavaScriptAdapter, 'node', lambda self, *a, **k: {})
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}, generators=[
        {'name': 't', 'method': 'testpilot', 'impl': 'author-tool', 'tool_path': '/tp', 'params': {'completions': 3}}]))
    explored = [dict(accessPath=path, descriptor=dict(type='function'), packageName='tiny')
                for path in ('tiny.format', 'tiny.Box', 'tiny.Box.prototype.open')]
    answers = [{'tiny.Box.prototype.open': 'src/m.js', 'tiny.Box': 'src/m.js'}]
    given, printed, answers_of = [], [''], [[['test 1'], ['']]]

    def run_tool(self, tool, package, output, key, extra, log_name, timeout):
        output.mkdir(parents=True, exist_ok=True)
        (exp/'log').write_text('$ node run.js\n'+printed[0])
        if '--api' not in extra:
            write_json(output/'api.json', explored)
        else:
            given.append(read_json(Path(extra[extra.index('--api')+1])))
            write_json(output/'report.json', {})
            # Two prompts; the second got a null completion, which is the empty answer.
            write_json(output/'prompts.json', dict(prompts=[dict(completions=completions) for completions in answers_of[0]]))
            (output/'tests').mkdir()
            (output/'tests/test_0.js').write_text("it('opens', function () {});\n")
        return dict(exit_code=0, log='log')

    monkeypatch.setattr(testpilot, '_read', lambda model: 'key')
    monkeypatch.setattr(testpilot.TestPilotJavaScript, 'tool', lambda self: (tmp_path/'tool', dict(commit='c0ffee', origin='')))
    monkeypatch.setattr(testpilot.TestPilotJavaScript, 'run_tool', run_tool)
    monkeypatch.setattr(testpilot, 'explored_access', lambda exp, config, context, api: answers[0])
    generator = lambda: testpilot.TestPilotJavaScript(exp, config, config['generators'][0])
    directory = exp/'generated/t/round1'
    result = generator().generate(1)
    # testpilot2 gets the explored functions a scope file defines, in the order it explored them.
    assert [entry['accessPath'] for entry in given[0]] == ['tiny.Box', 'tiny.Box.prototype.open']
    assert read_json(directory/'api-scope.json') == [dict(path='tiny.Box', file='src/m.js'),
                                                      dict(path='tiny.Box.prototype.open', file='src/m.js')]
    record = read_json(directory/'generation.json')
    assert (record['api'], record['explored'], record['targets']) == (2, 3, testpilot.TARGETS)
    # Two prompts with three completions each are six requests.
    assert [file.name for file in result.files] == ['test_0.js'] and len(result.calls) == 6
    # The saved generation is reused, but not one whose targets were chosen by another rule.
    assert generator().generate(1).files == result.files and len(given) == 1
    write_json(directory/'generation.json', {key: value for key, value in record.items() if key != 'targets'})
    with pytest.raises(RuntimeError, match='another rule.*--group t --force'):
        generator().generate(1)
    # testpilot2 goes on after a request that got no answer and says so: that call failed.
    (directory/'generation.json').unlink()
    printed[0] = 'Failed to get completions: Request failed with status code 503\nA test printed: Failed to get completions: x\n'
    partly = generator().generate(1)
    assert [call['status'] for call in partly.calls] == ['ok']*5+['failed'] and len(given) == 2
    assert read_json(directory/'generation.json')['calls'] == partly.calls
    # With no answer at all nothing is saved as a round, so the next run asks again.
    (directory/'generation.json').unlink()
    printed[0] = 'Failed to get completions: timeout of 60000ms exceeded\n'*6
    with pytest.raises(JavaScriptError, match=r'no answer to any of its 6 requests \(6 reported as failed\)'):
        generator().generate(1)
    assert not (directory/'generation.json').exists() and len(given) == 3
    # The same when the tool reported no request as failed but has no answer to any prompt
    # (replies without a choice, to a tool that takes them for answers).
    printed[0], kept, answers_of[0] = '', answers_of[0], [[], []]
    with pytest.raises(JavaScriptError, match=r'no answer to any of its 6 requests \(0 reported as failed\)'):
        generator().generate(1)
    assert not (directory/'generation.json').exists() and len(given) == 4
    # Once the answers are back, the next run asks again and saves the round.
    answers_of[0] = kept
    again = generator().generate(1)
    assert [call['status'] for call in again.calls] == ['ok']*6 and len(given) == 5
    assert [file.name for file in again.files] == ['test_0.js']
    (directory/'generation.json').unlink()
    # Without the package loaded where tests run, no function is known to be in scope.
    answers[0] = None
    with pytest.raises(JavaScriptError, match='did not load'):
        generator().generate(1)
    assert len(given) == 5


def test_testpilot_deals_its_functions_out_to_several_processes(tmp_path, monkeypatch):
    import threading
    from test_survival.io import read_json, write_json
    from test_survival.js.adapter import JavaScriptAdapter, JavaScriptError
    from test_survival.js.generators import testpilot
    exp, root = tmp_path/'exp', tmp_path/'checkout'
    (root/'src').mkdir(parents=True)
    (root/'package.json').write_text(json.dumps(dict(name='tiny', version='1.0.0', main='src/m.js')))
    (root/'src/m.js').write_text('module.exports = {};\n')
    write_json(exp/'results/anchor.json', dict(sha='abc'))
    write_json(exp/'population/scope.json', dict(classes=[dict(file='src/m.js', functions=[])]))
    monkeypatch.setattr(JavaScriptAdapter, 'root', lambda self, index: root)
    monkeypatch.setattr(JavaScriptAdapter, 'node', lambda self, *a, **k: {})
    settings = lambda workers, limit=60: validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}, generators=[
        {'name': 't', 'method': 'testpilot', 'impl': 'author-tool', 'tool_path': '/tp',
         'params': {'completions': 2, 'time_limit': limit, **({'workers': workers} if workers else {})}}]))
    paths = ['tiny.a', 'tiny.b', 'tiny.c', 'tiny.d', 'tiny.e']
    explored = [dict(accessPath=path, descriptor=dict(type='function'), packageName='tiny') for path in paths]
    given, lock, exits, printed = {}, threading.Lock(), {}, {}

    def run_tool(self, tool, package, output, key, extra, log_name, timeout, **how):
        output.mkdir(parents=True, exist_ok=True)
        (exp/f'{log_name}.log').write_text('$ node run.js\n'+printed.get(log_name, ''))
        if '--api' not in extra:
            write_json(output/'api.json', explored)
            return dict(exit_code=0, log=f'{log_name}.log')
        functions = [entry['accessPath'] for entry in read_json(Path(extra[extra.index('--api')+1]))]
        with lock:
            given[log_name] = dict(functions=functions, package=package, output=output, how=how, limit=extra[extra.index('--timeLimit')+1])
        code = exits.get(log_name, 0)
        if code == 'wait':
            # Goes on until another process fails, as the real command would be stopped.
            assert how['stop'].wait(10)
            return dict(exit_code='stopped', log=f'{log_name}.log')
        if code == 0:
            write_json(output/'report.json', {})
            write_json(output/'prompts.json', dict(prompts=[dict(completions=['test']) for function in functions]))
            (output/'tests').mkdir()
            for number, function in enumerate(functions):
                (output/f'tests/test_{number}.js').write_text(f"it('{function}', function () {{}});\n")
        return dict(exit_code=code, log=f'{log_name}.log')

    monkeypatch.setattr(testpilot, '_read', lambda model: 'key')
    monkeypatch.setattr(testpilot.TestPilotJavaScript, 'tool', lambda self: (tmp_path/'tool', dict(commit='c0ffee', origin='')))
    monkeypatch.setattr(testpilot.TestPilotJavaScript, 'run_tool', run_tool)
    monkeypatch.setattr(testpilot, 'explored_access', lambda exp, config, context, api: {path: 'src/m.js' for path in paths})
    generator = lambda workers, limit=60: testpilot.TestPilotJavaScript(exp, settings(workers, limit), settings(workers, limit)['generators'][0])
    directory = exp/'generated/t/round1'
    # Two processes take the functions in turn, in the order explored, each on its own copy of the package,
    # in its own output folder and with the whole time limit.
    result = generator(2).generate(1)
    assert given['generate-part-01']['functions'] == ['tiny.a', 'tiny.c', 'tiny.e']
    assert given['generate-part-02']['functions'] == ['tiny.b', 'tiny.d']
    assert given['generate-part-01']['package'] != given['generate-part-02']['package']
    assert [given[name]['output'] for name in sorted(given)] == [directory/'testpilot-output'/part for part in ('part-01', 'part-02')]
    assert {run['limit'] for run in given.values()} == {'60'} and given['generate-part-01']['how']['stop'] is given['generate-part-02']['how']['stop']
    # Every process numbers its tests from zero: a source file carries its process, and none is lost.
    assert [file.name for file in result.files] == ['part-01-test_0.js', 'part-01-test_1.js', 'part-01-test_2.js',
                                                    'part-02-test_0.js', 'part-02-test_1.js']
    assert "it('tiny.d'" in (directory/'sources/part-02-test_1.js').read_text()
    record = read_json(directory/'generation.json')
    # Five prompts with two completions each are ten requests, whatever process sent them.
    assert len(result.calls) == 10 and record['api'] == 5 and record['processes'] == 2 and 'out_of_time' not in record
    assert record['reports'] == ['testpilot-output/part-01/report.json', 'testpilot-output/part-02/report.json']
    assert (record['time_limit'], record['repeated_sources']) == (60, 0)
    # The saved round is that of two processes: it is reused by a run of two, with any time limit since it
    # did not run out of time, and refused by a run of another number, which would reach other functions
    # before the limit. No more processes than functions are counted.
    given.clear()
    assert generator(2).generate(1).files == result.files and generator(2, 120).generate(1).files == result.files
    for workers, now in ((None, 1), (1, 1), (3, 3), (8, 5)):
        with pytest.raises(RuntimeError, match=rf'made by 2 testpilot2 process\(es\), and params.workers now gives {now}; .*--group t --force'):
            generator(workers).generate(1)
    assert given == {}
    # A round saved before the number was recorded was made by one process, whatever params.workers said.
    # It does not say what time limit it had or whether it reached every function, so it is kept only
    # while the group's rounds are those of this very configuration.
    from test_survival.config import stage_hash
    write_json(directory/'generation.json', {key: value for key, value in record.items() if key not in ('processes', 'time_limit')})
    with pytest.raises(RuntimeError, match=r'does not say what time limit.*--group t --force'):
        generator(None).generate(1)
    write_json(exp/'generated/t/rounds.json', dict(config_hash=stage_hash(settings(None), 'generate', 't'), rounds=[]))
    assert generator(None).generate(1).files == result.files
    with pytest.raises(RuntimeError, match=r'does not say what time limit.*--group t --force'):
        generator(None, 600).generate(1)
    with pytest.raises(RuntimeError, match=r'made by 1 testpilot2 process\(es\), and params.workers now gives 2'):
        generator(2).generate(1)
    assert given == {}
    (exp/'generated/t/rounds.json').unlink()
    # A process that fails stops the others, and no round is saved from those that were left.
    (directory/'generation.json').unlink()
    given.clear()
    exits.update({'generate-part-01': 'wait', 'generate-part-02': 1})
    with pytest.raises(JavaScriptError, match=r'generation failed; see generate-part-02\.log'):
        generator(2).generate(1)
    assert given['generate-part-01']['how']['stop'].is_set() and not (directory/'generation.json').exists()
    # The functions the time limit left out, and the requests that got no answer, are those of every process.
    exits.clear()
    printed.update({'generate-part-01': 'Time limit reached, 2 worklist items ignored.\nFailed to get completions: timeout\n',
                    'generate-part-02': 'Time limit reached, 1 worklist items ignored.\n'})
    late = generator(2).generate(1)
    assert read_json(directory/'generation.json')['out_of_time'] == 3
    assert [call['status'] for call in late.calls] == ['ok']*9+['failed']
    assert '3 of 5 functions not asked for' in (exp/'state/log.txt').read_text()
    # A round that ran out of time is not the round of a run with another time limit.
    given.clear()
    assert generator(2).generate(1).files == late.files
    with pytest.raises(RuntimeError, match=r'ran out of time at params.time_limit 60, which is now 600; .*--group t --force'):
        generator(2, 600).generate(1)
    assert given == {}
    # No more processes than functions; one process works as without the parameter.
    (directory/'generation.json').unlink()
    given.clear(), printed.clear()
    many = generator(8).generate(1)
    assert sorted(given) == [f'generate-part-0{number}' for number in range(1, 6)] and len(many.files) == 5
    (directory/'generation.json').unlink()
    given.clear()
    one = generator(1).generate(1)
    assert list(given) == ['generate'] and given['generate']['how'] == {} and given['generate']['output'] == directory/'testpilot-output'
    assert [file.name for file in one.files] == [f'test_{number}.js' for number in range(5)]
    assert read_json(directory/'generation.json')['report'] == 'testpilot-output/report.json'
    assert not (directory/'api-parts').exists() and not (directory/'testpilot-output/part-01').exists()


def test_matching_keeps_a_fixed_sample_of_developer_size(tmp_path):
    from test_survival.config import STAGES, stage_hash
    from test_survival.io import read_json, write_json
    from test_survival.js.stages.population import count_round, freeze
    generators = [{'name': 'big', 'method': 'ouedraogo', 'impl': 'native'}, {'name': 'small', 'method': 'ktester', 'impl': 'native'}]
    plain = validate(javascript(generators=generators))
    matched = validate(javascript(generators=generators, population={'matching': 'subsample-to-dev'}))
    # A change of the setting fixes the populations again and generates nothing again.
    assert [stage_hash(plain, s) != stage_hash(matched, s) for s in STAGES] == [False]*2+[True]*4
    assert all(stage_hash(plain, 'generate', g['name']) == stage_hash(matched, 'generate', g['name']) for g in generators)
    with pytest.raises(ConfigError, match='population.exclude'):
        validate(javascript(generators=generators, population={'exclude': {'big': ['a.test.js']}}))

    write_json(tmp_path/'dev/js-dev-units.json', {'dev': [dict(id=f'd::{n}', file='d.test.js', title=str(n)) for n in range(4)]})
    for name, count in (('big', 10), ('small', 3)):
        sources = tmp_path/'generated'/name/'round1/sources'
        sources.mkdir(parents=True)
        (sources/'a.test.js').write_text(''.join(f"it('t{n}', () => {{}});\n" for n in range(count)))
        count_round(tmp_path, plain, {'name': name}, sources.parent, [])
        write_json(tmp_path/'generated'/name/'rounds.json', dict(rounds=[dict(round=1, directory='round1')], stopped='max-rounds'))

    freeze(tmp_path, plain)
    everything = read_json(tmp_path/'results/frozen-denominators.json')
    assert {g: len(rows) for g, rows in everything.items()} == {'dev': 4, 'big': 10, 'small': 3}
    assert 'kept' not in (tmp_path/'population/funnel.md').read_text()

    assert freeze(tmp_path, matched) == 'Frozen: dev=4, big=4, small=3'
    frozen = read_json(tmp_path/'results/frozen-denominators.json')
    assert frozen['big'] == [row for row in everything['big'] if row in frozen['big']]  # order and content as counted
    assert frozen['dev'] == everything['dev'] and frozen['small'] == everything['small']
    with (tmp_path/'results/llm-tests.csv').open() as stream:
        listed = list(csv.DictReader(stream))
    assert [r['title'] for r in listed if r['group'] == 'big'] == [r['title'] for r in frozen['big']]
    assert '- big: 4 of 10 counted tests kept' in (tmp_path/'population/funnel.md').read_text()
    assert len(read_json(tmp_path/'generated/big/round1/population.json')['kept']) == 10
    freeze(tmp_path, matched)
    assert read_json(tmp_path/'results/frozen-denominators.json') == frozen


def test_matching_uses_the_first_configured_developer_group_frozen_or_not(tmp_path):
    from test_survival.config import stage_hash
    from test_survival.io import read_json, write_json
    from test_survival.js.stages.population import count_round, freeze
    def settings(frozen, *others):
        return validate(javascript(generators=[{'name': 'big', 'method': 'ouedraogo', 'impl': 'native'}],
                                   population={'matching': 'subsample-to-dev'},
                                   dev={'groups': [{'name': 'project', 'denominator': 'project', 'frozen': frozen}, *others]}))
    targeted = {'name': 'targeted', 'denominator': 'scope-targeted'}
    units = {name: [dict(id=f'd::{n}', file='d.test.js', title=str(n)) for n in range(count)] for name, count in (('project', 3), ('targeted', 1))}
    write_json(tmp_path/'dev/js-dev-units.json', units)
    sources = tmp_path/'generated/big/round1/sources'
    sources.mkdir(parents=True)
    (sources/'a.test.js').write_text(''.join(f"it('t{n}', () => {{}});\n" for n in range(5)))
    count_round(tmp_path, settings(True), {'name': 'big'}, sources.parent, [])
    write_json(tmp_path/'generated/big/rounds.json', dict(rounds=[dict(round=1, directory='round1')], stopped='max-rounds'))

    # The generate hash leaves `frozen` out, so both settings have to give one sample.
    assert stage_hash(settings(True, targeted), 'generate') == stage_hash(settings(False, targeted), 'generate')
    freeze(tmp_path, settings(True, targeted))
    sample = read_json(tmp_path/'results/frozen-denominators.json')['big']
    assert len(sample) == 3
    assert freeze(tmp_path, settings(False, targeted)) == 'Frozen: targeted=1, big=3'
    assert read_json(tmp_path/'results/frozen-denominators.json')['big'] == sample
    assert freeze(tmp_path, settings(False)) == 'Frozen: big=3'
    assert read_json(tmp_path/'results/frozen-denominators.json')['big'] == sample


def test_tests_left_out_of_a_sample_do_not_judge_the_kept_ones():
    from test_survival.js.stages.population import units
    text = "for (const n of [1, 2]) it(`adds ${n}`, () => {});\nit('adds 3', () => {});\nit('other', () => {});\n"
    loop, literal, _ = units('a.test.js', text)
    run = dict(units={}, load_errors={}, timeouts=[], crashes={})
    for title, line, column, state in (('adds 1', loop['line'], loop['column'], 'pass'), ('adds 2', loop['line'], loop['column'], 'pass'),
                                       ('adds 3', literal['line'], literal['column'], 'fail')):
        run['units'][f'a.test.js::{title}'] = dict(id=f'a.test.js::{title}', file='a.test.js', title=title, titles=[title],
                                                   line=line, column=column, state=state)
    # `adds 3` fits the loop's pattern and is not in the sample; it was declared elsewhere, so the loop keeps passing.
    [kept] = classify([loop], run)
    assert kept['state'] == 'pass' and kept['instances'] == 2


def test_testpilot_processes_freeze_the_tests_one_process_would(tmp_path, monkeypatch):
    from test_survival.io import read_json, write_json
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.generators import testpilot
    from test_survival.js.stages import generate
    root = tmp_path/'checkout'
    (root/'src').mkdir(parents=True)
    (root/'package.json').write_text(json.dumps(dict(name='tiny', version='1.0.0', main='src/m.js')))
    (root/'src/m.js').write_text('module.exports = {};\n')
    monkeypatch.setattr(JavaScriptAdapter, 'root', lambda self, index: root)
    monkeypatch.setattr(JavaScriptAdapter, 'node', lambda self, *a, **k: {})
    paths = [f'tiny.f{number}' for number in range(6)]
    explored = [dict(accessPath=path, descriptor=dict(type='function'), packageName='tiny') for path in paths]

    def run_tool(self, tool, package, output, key, extra, log_name, timeout, **how):
        output.mkdir(parents=True, exist_ok=True)
        (self.exp/f'{log_name}.log').write_text('$ node run.js\n')
        if '--api' not in extra:
            write_json(output/'api.json', explored)
            return dict(exit_code=0, log=f'{log_name}.log')
        functions = read_json(Path(extra[extra.index('--api')+1]))
        # The model gives every prompt the same test. testpilot2 writes one file for one test source,
        # and one more for the test only this process got.
        write_json(output/'report.json', {})
        write_json(output/'prompts.json', dict(prompts=[dict(completions=['same']) for function in functions]))
        (output/'tests').mkdir()
        (output/'tests/test_0.js').write_text("it('is the same test', function () {});\n")
        if any(function['accessPath'] == 'tiny.f1' for function in functions):
            (output/'tests/test_1.js').write_text("it('is another test', function () {});\n")
        return dict(exit_code=0, log=f'{log_name}.log')

    monkeypatch.setattr(testpilot, '_read', lambda model: 'key')
    monkeypatch.setattr(testpilot.TestPilotJavaScript, 'tool', lambda self: (tmp_path/'tool', dict(commit='c0ffee', origin='')))
    monkeypatch.setattr(testpilot.TestPilotJavaScript, 'run_tool', run_tool)
    monkeypatch.setattr(testpilot, 'explored_access', lambda exp, config, context, api: {path: 'src/m.js' for path in paths})
    monkeypatch.setattr(generate, 'verify_tools', lambda *a: None)
    monkeypatch.setattr(generate, 'freeze', lambda exp, config: 'populations fixed')
    outcome = {}
    for workers in (1, 3):
        exp = tmp_path/f'exp{workers}'
        write_json(exp/'results/anchor.json', dict(sha='abc'))
        write_json(exp/'population/scope.json', dict(classes=[dict(file='src/m.js', functions=[])]))
        (exp/'dev').mkdir(parents=True)
        (exp/'dev/dev-denominator.csv').write_text('id\na\nb\nc\n')
        config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}, generators=[
            {'name': 't', 'method': 'testpilot', 'impl': 'author-tool', 'tool_path': '/tp', 'params': {'workers': workers},
             'rounds': {'max': 2, 'until_dev_matched': True}}]))
        generate.run(exp, config)
        rounds = read_json(exp/'generated/t/rounds.json')
        outcome[workers] = (rounds['stopped'], [entry['funnel']['tests'] for entry in rounds['rounds']],
                            [entry['model_calls'] for entry in rounds['rounds']])
    # Three developer tests. One process writes the repeated test once and the other test: two tests in a
    # round, so a second round follows. Three processes each write the repeated test; taken as three it
    # would match the developer tests after one round.
    assert outcome[1] == ('dev-matched', [2, 2], [6, 6]) and outcome[3] == outcome[1]
    record = read_json(tmp_path/'exp3/generated/t/round1/generation.json')
    assert [Path(file).name for file in record['files']] == ['part-01-test_0.js', 'part-02-test_1.js']
    # Every request is still counted, and every process's own output is kept as it was written.
    assert (len(record['calls']), record['repeated_sources']) == (6, 2)
    assert all((tmp_path/f'exp3/generated/t/round1/testpilot-output/part-0{part}/tests/test_0.js').is_file() for part in (1, 2, 3))


def test_a_command_is_stopped_when_asked(tmp_path):
    import sys
    import threading
    from test_survival.js.adapter import JavaScriptAdapter
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    adapter, stop = JavaScriptAdapter(tmp_path/'exp', config), threading.Event()
    threading.Timer(0.3, stop.set).start()
    started = time.monotonic()
    result = adapter.execute([sys.executable, '-c', 'import time; time.sleep(60)'], tmp_path, tmp_path/'exp/log', 60, stop=stop)
    assert result['exit_code'] == 'stopped' and time.monotonic()-started < 10
    # A command that ends by itself is not touched by an event that is never set.
    assert adapter.execute([sys.executable, '-c', 'pass'], tmp_path, tmp_path/'exp/log', 60, stop=threading.Event())['exit_code'] == 0
    # What the command started is stopped with it: the tool's test runner must not go on in a folder
    # the caller cleans or uses again.
    began, late = tmp_path/'began', tmp_path/'late'
    child = f'import pathlib, time; pathlib.Path({str(began)!r}).write_text("x"); time.sleep(1.5); pathlib.Path({str(late)!r}).write_text("x")'
    parent = f'import subprocess, sys, time; subprocess.Popen([sys.executable, "-c", {child!r}]); time.sleep(60)'

    def stop_once_begun(stop):
        while not began.exists():
            time.sleep(0.05)
        stop.set()

    stop = threading.Event()
    threading.Thread(target=stop_once_begun, args=(stop,), daemon=True).start()
    assert adapter.execute([sys.executable, '-c', parent], tmp_path, tmp_path/'exp/log', 60, stop=stop)['exit_code'] == 'stopped'
    time.sleep(2.5)
    assert began.exists() and not late.exists()


def test_generate_keeps_no_testpilot_round_of_another_target_rule(tmp_path, monkeypatch):
    from test_survival.config import stage_hash
    from test_survival.generators.base import RoundResult
    from test_survival.io import read_json, write_json
    from test_survival.js.generators import testpilot
    from test_survival.js.stages import generate
    exp = tmp_path/'exp'
    config = validate(javascript(generators=[
        {'name': name, 'method': 'testpilot', 'impl': 'author-tool', 'tool_path': '/tp'} for name in ('alpha', 'beta')]))
    (exp/'dev').mkdir(parents=True)
    (exp/'dev/dev-denominator.csv').write_text('id\n')

    def saved(name, stopped='exhausted', **record):
        # A group whose only round ended generation, or with stopped=None was to be followed by another.
        write_json(exp/'generated'/name/'round1/generation.json', dict(files=[], calls=[], **record))
        write_json(exp/'generated'/name/'rounds.json', dict(config_hash=stage_hash(config, 'generate', name), stopped=stopped,
                                                            rounds=[dict(round=1, directory='round1')]))

    made = []

    class Fake:
        def __init__(self, exp, config, group):
            self.group = group

        def generate(self, round_no):
            made.append(self.group['name'])
            write_json(exp/'generated'/self.group['name']/f'round{round_no}/generation.json', dict(files=[], calls=[], targets=testpilot.TARGETS))
            return RoundResult(files=[], calls=[])

    monkeypatch.setitem(generate.IMPLEMENTATIONS, 'testpilot', Fake)
    monkeypatch.setattr(generate, 'verify_tools', lambda *a: None)
    monkeypatch.setattr(generate, 'count_round', lambda exp, config, g, directory, kept, files: (kept, dict(files=0, files_with_tests=0)))
    monkeypatch.setattr(generate, 'decision', lambda *a: 'exhausted')
    monkeypatch.setattr(generate, 'freeze', lambda exp, config: 'populations fixed')
    # alpha was generated under the name rule and ended; beta is not generated yet. Generating beta,
    # with or without naming it, would fix both groups' populations side by side.
    saved('alpha')
    for arguments in ({}, dict(group='beta')):
        with pytest.raises(RuntimeError, match=r'generated/alpha/round1/generation.json chose its targets by another rule.*--group alpha --force'):
            generate.run(exp, config, **arguments)
    assert made == []
    # Generating alpha again replaces its round, and beta follows in a later run.
    assert 'not yet: beta' in generate.run(exp, config, group='alpha', force=True)
    assert 'populations fixed' in generate.run(exp, config)
    assert made == ['alpha', 'beta']
    assert all(read_json(exp/'generated'/name/'round1/generation.json')['targets'] == testpilot.TARGETS for name in ('alpha', 'beta'))
    # Generating one group again does not keep a round of the other rule in the other group.
    saved('beta')
    with pytest.raises(RuntimeError, match='--group beta --force'):
        generate.run(exp, config, group='alpha', force=True)
    assert (exp/'generated/alpha/round1/generation.json').is_file() and made == ['alpha', 'beta']
    # An experiment whose generate stage is complete keeps the rounds it has.
    saved('alpha')
    write_json(exp/'state/generate.json', dict(status='completed', config_hash=stage_hash(config, 'generate')))
    assert generate.run(exp, config).startswith('alpha: already generated; beta: already generated')
    assert made == ['alpha', 'beta']
    # Both groups are of the other rule now. Generating either again would stop at the other,
    # so the error names the rerun that works: all groups.
    for name in ('alpha', 'beta'):
        with pytest.raises(RuntimeError, match=r'cannot be kept either \(alpha, beta\).*--force and without --group') as stopped:
            generate.run(exp, config, group=name, force=True)
        assert '--group alpha' not in str(stopped.value) and '--group beta' not in str(stopped.value)
    assert made == ['alpha', 'beta']
    assert 'populations fixed' in generate.run(exp, config, force=True)
    assert made == ['alpha', 'beta', 'alpha', 'beta']
    assert all(read_json(exp/'generated'/name/'round1/generation.json')['targets'] == testpilot.TARGETS for name in ('alpha', 'beta'))
    # The rule before this one took the same definition for the same function. A run of that version
    # that was interrupted after round 1 gets no round 2 of this rule beside it: it stops before generating.
    before = 'explored functions that a scope file defines'
    assert before != testpilot.TARGETS
    (exp/'state/generate.json').unlink()
    saved('alpha', stopped=None, targets=before)
    saved('beta', targets=testpilot.TARGETS)
    for arguments in ({}, dict(group='alpha')):
        with pytest.raises(RuntimeError, match=r'generated/alpha/round1/generation.json chose its targets by another rule.*--group alpha --force'):
            generate.run(exp, config, **arguments)
    assert made == ['alpha', 'beta', 'alpha', 'beta']


def test_generate_keeps_no_ktester_round_of_another_target_rule(tmp_path, monkeypatch):
    from test_survival.config import stage_hash
    from test_survival.generators.base import RoundResult
    from test_survival.io import read_json, write_json
    from test_survival.js.generators import ktester, testpilot
    from test_survival.js.stages import generate
    exp = tmp_path/'exp'
    config = validate(javascript(generators=[
        {'name': 'alpha', 'method': 'ktester', 'impl': 'native'}, {'name': 'beta', 'method': 'ktester', 'impl': 'native'},
        {'name': 'gamma', 'method': 'testpilot', 'impl': 'author-tool', 'tool_path': '/tp'}]))
    (exp/'dev').mkdir(parents=True)
    (exp/'dev/dev-denominator.csv').write_text('id\n')
    now = dict(ktester=[dict(id='src.stats.mean', file=None, calls=[])], testpilot=dict(files=[], calls=[], targets=testpilot.TARGETS))
    # What a version before the rule was recorded saved: KTester's targets were the scope's names only.
    before = [dict(id='src.stats.mean', file=None, calls=[])]

    def saved(name, record, stopped='exhausted', rule=None, repair=ktester.KTESTER_REPAIR_RULE):
        write_json(exp/'generated'/name/'round1/generation.json', record)
        (exp/'generated'/name/'round1/targets.json').unlink(missing_ok=True)
        if rule:
            write_json(exp/'generated'/name/'round1/targets.json', dict(rule=rule, targets=len(record), **(dict(repair=repair) if repair else {})))
        write_json(exp/'generated'/name/'rounds.json', dict(config_hash=stage_hash(config, 'generate', name), stopped=stopped,
                                                            rounds=[dict(round=1, directory='round1')]))

    made = []

    def fake(method):
        class Fake:
            def __init__(self, exp, config, group):
                self.group = group

            def generate(self, round_no):
                made.append(self.group['name'])
                write_json(exp/'generated'/self.group['name']/f'round{round_no}/generation.json', now[method])
                if method == 'ktester':
                    write_json(exp/'generated'/self.group['name']/f'round{round_no}/targets.json', dict(rule=ktester.TARGETS, repair=ktester.KTESTER_REPAIR_RULE, targets=1))
                return RoundResult(files=[], calls=[])
        return Fake

    for method in now:
        monkeypatch.setitem(generate.IMPLEMENTATIONS, method, fake(method))
    monkeypatch.setattr(generate, 'verify_tools', lambda *a: None)
    monkeypatch.setattr(generate, 'count_round', lambda exp, config, g, directory, kept, files: (kept, dict(files=0, files_with_tests=0)))
    monkeypatch.setattr(generate, 'decision', lambda *a: 'exhausted')
    monkeypatch.setattr(generate, 'freeze', lambda exp, config: 'populations fixed')
    # alpha ended under the rule before; the others are not generated yet. Generating them, with or
    # without naming one, would fix alpha's population of the other rule beside theirs.
    saved('alpha', before)
    for arguments in ({}, dict(group='beta'), dict(group='gamma')):
        with pytest.raises(RuntimeError, match=r'generated/alpha/round1/generation.json chose its targets by another rule.*--group alpha --force'):
            generate.run(exp, config, **arguments)
    assert made == []
    # So would a second round beside a first one of the rule before, when that run was interrupted.
    saved('alpha', before, stopped=None)
    with pytest.raises(RuntimeError, match='--group alpha --force'):
        generate.run(exp, config, group='alpha')
    assert made == []
    # Generating alpha again replaces its round; the others follow.
    assert 'not yet: beta, gamma' in generate.run(exp, config, group='alpha', force=True)
    assert 'populations fixed' in generate.run(exp, config)
    assert made == ['alpha', 'beta', 'gamma']
    assert read_json(exp/'generated/alpha/round1/generation.json') == now['ktester']
    # A round that found no target and says its rule is kept: nothing is generated.
    saved('beta', [], rule=ktester.TARGETS)
    assert 'populations fixed' in generate.run(exp, config)
    assert 'populations fixed' in generate.run(exp, config, group='alpha', force=True)
    assert made == ['alpha', 'beta', 'gamma', 'alpha']
    # One saved before rounds said their rule holds nothing either, and is not kept: the rule
    # before found no target where this one can. Generating alpha again would fix beta's none beside it.
    saved('beta', [])
    for arguments in ({}, dict(group='alpha', force=True), dict(group='gamma', force=True)):
        with pytest.raises(RuntimeError, match=r'generated/beta/round1/generation.json chose its targets by another rule.*--group beta --force'):
            generate.run(exp, config, **arguments)
    assert made == ['alpha', 'beta', 'gamma', 'alpha']
    assert 'populations fixed' in generate.run(exp, config, group='beta', force=True)
    so_far = ['alpha', 'beta', 'gamma', 'alpha', 'beta']
    assert made == so_far and read_json(exp/'generated/beta/round1/targets.json')['rule'] == ktester.TARGETS
    # A KTester group and a TestPilot group of other rules: one rerun for all groups.
    saved('alpha', before)
    saved('gamma', dict(files=[], calls=[]))
    for name in ('alpha', 'gamma'):
        with pytest.raises(RuntimeError, match=r'cannot be kept either \(alpha, gamma\).*--force and without --group'):
            generate.run(exp, config, group=name, force=True)
    assert made == so_far
    assert 'populations fixed' in generate.run(exp, config, force=True)
    so_far += ['alpha', 'beta', 'gamma']
    assert made == so_far
    # The same for a KTester group of another rule and a TestPilot group whose round another number of
    # processes made: either rerun alone would stop at the other group.
    saved('alpha', before)
    saved('gamma', dict(now['testpilot'], processes=3, time_limit=18000, api=6))
    for name in ('alpha', 'gamma'):
        with pytest.raises(RuntimeError, match=r'cannot be kept either \(alpha, gamma\).*--force and without --group') as stopped:
            generate.run(exp, config, group=name, force=True)
        assert '--group alpha' not in str(stopped.value) and '--group gamma' not in str(stopped.value)
    # One such group alone is named.
    saved('alpha', now['ktester'], rule=ktester.TARGETS)
    with pytest.raises(RuntimeError, match=r'made by 3 testpilot2 process\(es\).*--group gamma --force'):
        generate.run(exp, config, group='alpha', force=True)
    assert made == so_far
    assert 'populations fixed' in generate.run(exp, config, group='gamma', force=True)
    so_far += ['gamma']
    # A KTester round whose targets this rule chose and whose files another rule repaired (one of the version that
    # repaired a file until every test of it passed says no repair rule) is not kept either, whatever group is asked for.
    for repair in (None, 'until-every-test-passed'):
        saved('alpha', now['ktester'], rule=ktester.TARGETS, repair=repair)
        for arguments in ({}, dict(group='alpha'), dict(group='beta', force=True)):
            with pytest.raises(RuntimeError, match=r'generated/alpha/round1/generation.json repaired its files by another rule.*'
                                                     r'--group alpha --force'):
                generate.run(exp, config, **arguments)
    # With a second group that cannot be kept, the rerun is the one for all groups.
    saved('beta', now['ktester'], rule=ktester.TARGETS, repair=None)
    with pytest.raises(RuntimeError, match=r'repaired its files by another rule.*cannot be kept either \(alpha, beta\).*--force and without --group'):
        generate.run(exp, config, group='alpha', force=True)
    # A round with no record repaired nothing: it is kept as it is.
    saved('beta', [], rule=ktester.TARGETS, repair=None)
    assert made == so_far
    assert 'populations fixed' in generate.run(exp, config, group='alpha', force=True)
    assert made == so_far+['alpha'] and read_json(exp/'generated/alpha/round1/targets.json')['repair'] == ktester.KTESTER_REPAIR_RULE
    # A round of that rule that had not ended (a record, model calls, no generation.json) is found as early: before a
    # group ahead of it that has nothing yet generates, whatever group is asked for. That group gets no output.
    so_far = list(made)
    shutil.rmtree(exp/'generated/alpha')
    for part in ('records/src.stats.mean.json', 'runs/src.stats.total/init/request.json'):
        saved('beta', now['ktester'], stopped=None, rule=ktester.TARGETS, repair=None)
        (exp/'generated/beta/round1/generation.json').unlink()
        write_json(exp/'generated/beta/round1'/part, {})
        for arguments in ({}, dict(group='alpha'), dict(group='alpha', force=True), dict(group='beta')):
            with pytest.raises(RuntimeError, match=r'generated/beta/round1 repaired its files by another rule.*--group beta --force'):
                generate.run(exp, config, **arguments)
        assert made == so_far and not (exp/'generated/alpha').exists()
        shutil.rmtree(exp/'generated/beta/round1')
    # A round folder with nothing in it was not begun: both groups are generated.
    (exp/'generated/beta/round1').mkdir()
    write_json(exp/'generated/beta/round1/targets.json', dict(rule=ktester.TARGETS, targets=1))
    assert 'populations fixed' in generate.run(exp, config)
    assert made == so_far+['alpha', 'beta']


def test_generate_keeps_no_testpilot_round_this_configuration_would_not_make(tmp_path, monkeypatch):
    from test_survival.config import stage_hash
    from test_survival.generators.base import RoundResult
    from test_survival.io import write_json
    from test_survival.js.generators import testpilot
    from test_survival.js.stages import generate
    settings = lambda **params: validate(javascript(generators=[
        {'name': 't', 'method': 'testpilot', 'impl': 'author-tool', 'tool_path': '/tp', 'params': params,
         'rounds': {'max': 2, 'until_dev_matched': True}}]))
    made = []

    class Fake:
        def __init__(self, exp, config, group):
            self.exp, self.group = exp, group

        def generate(self, round_no):
            made.append(round_no)
            write_json(self.exp/'generated/t'/f'round{round_no}/generation.json',
                       dict(files=[], calls=[], targets=testpilot.TARGETS, api=6, processes=1, time_limit=18000))
            return RoundResult(files=[], calls=[])

    monkeypatch.setitem(generate.IMPLEMENTATIONS, 'testpilot', Fake)
    monkeypatch.setattr(generate, 'verify_tools', lambda *a: None)
    monkeypatch.setattr(generate, 'freeze', lambda exp, config: 'populations fixed')

    def experiment(name, config, developer_tests, complete, **record):
        # One saved round of six functions with one test, which ended generation when there was one developer test.
        exp = tmp_path/name
        (exp/'dev').mkdir(parents=True)
        (exp/'dev/dev-denominator.csv').write_text('id\n'+''.join(f'd{number}\n' for number in range(developer_tests)))
        write_json(exp/'generated/t/round1/generation.json', dict(files=[], calls=[], targets=testpilot.TARGETS, api=6, **record))
        write_json(exp/'generated/t/round1/population.json',
                   dict(funnel=dict(files=1, files_with_tests=1), kept=[dict(id='round1/sources/test_0.js::a')], files=[]))
        write_json(exp/'generated/t/rounds.json', dict(config_hash=stage_hash(config, 'generate', 't'), stopped='dev-matched',
                                                       rounds=[dict(round=1, directory='round1')]))
        if complete:
            write_json(exp/'state/generate.json', dict(status='completed', config_hash=stage_hash(config, 'generate')))
        return exp

    three = settings(workers=3)
    # A version before this one took params.workers but ran one process. Its round was made by one, and
    # this configuration makes rounds of three: it is neither followed by a round of three (the developer
    # tests are three now, so generation would go on) nor taken as this configuration's saved stop.
    for name, developer_tests, complete in (('follows', 3, False), ('follows-complete', 3, True), ('stands', 1, False)):
        with pytest.raises(RuntimeError, match=r'round1/generation.json was made by 1 testpilot2 process\(es\), and params.workers '
                                               r'now gives 3; .*--group t --force'):
            generate.run(experiment(name, three, developer_tests, complete), three)
    assert made == []
    # A stage that is complete and has nothing to add keeps the rounds it has.
    assert generate.run(experiment('complete', three, 1, True), three).startswith('t: already generated')
    # The same configuration with the round of one process goes on as before.
    one = settings()
    assert 't: max-rounds' in generate.run(experiment('one', one, 3, False), one) and made == [2]
    # A round of that version does not say what time limit it had or whether it reached every function.
    # Under another time limit, with the same number of processes, it is not taken for that limit's round.
    made.clear()
    longer = settings(time_limit=36000)
    exp = experiment('limit', one, 3, False)
    for arguments in ({}, dict(group='t')):
        with pytest.raises(RuntimeError, match=r'does not say what time limit it had.*--group t --force'):
            generate.run(exp, longer, **arguments)
    assert made == []
    assert 'populations fixed' in generate.run(exp, longer, group='t', force=True) and made == [1, 2]
    # A round that says it reached every function is kept under another time limit; one that ran out of time is not.
    made.clear()
    assert 'populations fixed' in generate.run(experiment('known', one, 3, False, processes=1, time_limit=18000), longer) and made == [1, 2]
    made.clear()
    with pytest.raises(RuntimeError, match=r'ran out of time at params.time_limit 18000, which is now 36000'):
        generate.run(experiment('short', one, 3, False, processes=1, time_limit=18000, out_of_time=5), longer)
    assert made == []


def test_ktester_prompts_say_how_the_test_reaches_the_function():
    from test_survival.js.generators.context import reach
    from test_survival.js.generators.ktester import template
    values = dict(method_name='spread', class_name='src/stats.js', class_code='', package='tiny-stats', suite_title='"o\'clock"')
    for how in (reach(FOCAL, STATS, STATS['functions'][1], STATS_ACCESS), reach(FOCAL, STATS, STATS['functions'][0], None, STATS_EXPOSED)):
        init = template('init', context='', **values, **how)
        assert f"const {how['variable']} = require({how['specifier']});\n// Add other require statements" in init
        assert f"any function or variable that the {how['holder']} does not export" in init
        assert 'describe("o\'clock", function () {' in init  # the title is a string literal whatever the name holds
        code = template('gencode', initial_class='', cases_json='[]', context='', **values, **how)
        assert f"Do not access functions or variables that the {how['holder']} does not export." in code
        for prompt in (init, code, *(template(kind, code_to_fix='x', feedback='y', context='z', usage=how['usage'])
                                     for kind in ('repair-load', 'repair-run'))):
            assert how['usage'] in prompt and re.search(r'\{\w+\}', prompt) is None  # every placeholder is filled
            assert 'do not import any other library' in prompt
        for kind in ('repair-load', 'repair-run'):
            prompt = template(kind, code_to_fix='x', feedback='y', context='z', usage=how['usage'])
            assert 'It must not load the code under test from a relative path.' in prompt
            assert 'do not implement, copy or modify the code under test' in prompt


def test_ktester_loads_the_focal_module_itself_when_told_to():
    pytest.importorskip('tree_sitter_javascript')
    from test_survival.js.generators.context import reach
    from test_survival.js.generators.ktester import KTesterJavaScript, retarget_requires
    values = dict(package='tiny-stats', suite_title="'spread'", **reach(FOCAL, STATS, STATS['functions'][1], STATS_ACCESS))
    # The module file is the same object whatever the test binds it to.
    for code in ("const stats = require('../src/stats');\nstats.spread([1]);", "const { spread } = require('../../src/stats.js');\nspread([1]);",
                 "const spread = require('../src/stats').spread;\nspread([1]);", "const s = require('../src/stats.js');\nhelper(s);"):
        spec = code.split("require('")[1].split("'")[0]
        assert retarget_requires(code, values, 'src/stats.js') == code.replace(spec, 'tiny-stats/src/stats')
    for code in ("const expected = require('../../fixtures/stats.js');", "const text = \"require('../src/stats.js')\";"):
        assert retarget_requires(code, values, 'src/stats.js') == code
    # The rule repair adds the require the file was told to use, unless the file binds the name itself.
    assert KTesterJavaScript.rule_repair('stats.spread([1]);', values) == (
        "const assert = require('assert');\nconst stats = require('tiny-stats/src/stats');\nstats.spread([1]);")
    for code in ("const assert = require('assert');\nconst stats = require('tiny-stats').stats;\nstats.spread([1]);",
                 "const assert = require('assert');\nconst s = require('tiny-stats/src/stats');\n// stats\n",
                 "const assert = require('assert');\nrun.stats.spread([1]);"):
        assert KTesterJavaScript.rule_repair(code, values) == code


def test_a_developer_file_no_run_reports_is_counted_by_parsing(tmp_path, monkeypatch):
    from test_survival.io import read_json
    from test_survival.js.stages import scope
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'},
                                 dev={'stable_runs': 1}))
    frozen = tmp_path/'dev/js-tests-t'
    frozen.mkdir(parents=True)
    (frozen/'ok.test.js').write_text("const test = require('tap').test;\ntest('runs', (t) => t.end());\n")
    (frozen/'broken.test.js').write_text("const test = require('tap').test;\nrequire('./missing');\n"
                                         "test('suite', (t) => { t.test('one', (t) => t.end()); t.end(); });\n")
    class Adapter:
        def place_dev_tests(self, index): return frozen
        def root(self, index): return tmp_path
        def production_files(self, root): return []
        def run_tests(self, index, label, runner, base, paths, production, coverage, ui):
            assert (runner, ui) == ('tap', 'bdd')
            return dict(units={'ok.test.js::runs': dict(id='ok.test.js::runs', file='ok.test.js', title='runs', state='fail')},
                        load_errors={'broken.test.js': "Cannot find module './missing'"}, timeouts=[], crashes={})
    reported = scope.developer_units(tmp_path, config, Adapter())
    # A failing developer test stays; the file that did not load is counted by parsing.
    assert [r['id'] for r in reported] == ['ok.test.js::runs', 'broken.test.js::suite > one']
    assert read_json(tmp_path/'results/dev-at-t.json')['counted_by_parse'] == {'broken.test.js': 1}
    assert read_json(tmp_path/'results/dev-at-t.json')['run_and_parse'] == {
        'broken.test.js': dict(run=0, parse=1), 'ok.test.js': dict(run=1, parse=1)}


@pytest.mark.parametrize('rule', ['scope-targeted', 'project'])
def test_runtime_titles_record_compares_run_and_parsing(tmp_path, rule):
    from test_survival.io import read_json, write_json
    from test_survival.js.stages import runtime_titles
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'},
                                 dev={'denominator': rule},
                                 generators=[{'name': 'o', 'method': 'ouedraogo', 'impl': 'native'}]))
    write_json(tmp_path/'population/scope.json', {'classes': [{'file': 'src/mode.js'}, {'file': 'src/mean.js'}, {'file': 'src/empty.js'}]})
    write_json(tmp_path/'results/frozen-denominators.json', {
        'dev': [dict(id=f'mode.test.js::mode > {n} > one', file='mode.test.js', title='x') for n in ('mode', 'modeFast')]
               + [dict(id='mean.test.js::mean', file='mean.test.js', title='mean')]
               + ([dict(id=f'other.test.js::t{i}', file='other.test.js', title=f't{i}') for i in range(4)] if rule == 'project' else []),
        'o': [dict(id='a.js::adds ${n}', file='a.js', title='adds ${n}', titles=['adds ${n}'], patterns=[r'adds [\s\S]*']),
              dict(id='a.js::none ${k}', file='a.js', title='none ${k}', titles=['none ${k}'], patterns=[r'none [\s\S]*']),
              dict(id='a.js::old ${j}', file='a.js', title='old ${j}', titles=['old ${j}'], patterns=[r'old [\s\S]*']),
              dict(id='a.js::plain', file='a.js', title='plain')]})
    # `empty.test.js` holds one loop that ran nothing: no unit of the group comes from it, but it is the group's file.
    write_json(tmp_path/'results/dev-at-t.json', dict(run_and_parse={
        'mode.test.js': dict(run=2, parse=1), 'mean.test.js': dict(run=1, parse=1), 'empty.test.js': dict(run=0, parse=1),
        'other.test.js': dict(run=4, parse=3)}))
    # `old ${j}` is a record written before an unmatched pattern recorded `instances: 0`.
    write_json(tmp_path/'results/raw/0-o.json', dict(methods=[dict(id='a.js::adds ${n}', state='pass', instances=3),
                                                             dict(id='a.js::none ${k}', state='fail', instances=0),
                                                             dict(id='a.js::old ${j}', state='fail'),
                                                             dict(id='a.js::plain', state='pass')]))
    write_json(tmp_path/'results/raw/0-dev.json', dict(methods=[]))
    groups = runtime_titles.record(tmp_path, config)
    if rule == 'scope-targeted':
        # Only the files whose stem is a scope module; the empty loop's file counts by parsing.
        assert (groups['dev']['by_run'], groups['dev']['by_parse']) == (3, 3)
        assert groups['dev']['differing_files'] == [dict(file='empty.test.js', run=0, parse=1),
                                                    dict(file='mode.test.js', run=2, parse=1)]
    else:
        assert (groups['dev']['by_run'], groups['dev']['by_parse']) == (7, 6)
    assert (groups['o']['pattern_tests'], groups['o']['pattern_instances_at_0']) == (3, 3)
    assert [u['instances'] for u in groups['o']['pattern_units']] == [3, 0, 0]
    assert groups['o'].get('by_run') is None
    table = (tmp_path/'results/runtime-titles.md').read_text()
    if rule == 'scope-targeted':
        assert ('| dev | 3 | 3 | 3 | empty.test.js (0 by run, 1 by parsing), mode.test.js (2 by run, 1 by parsing) | 0 | 0 |'
                in table)
    assert '| o | 4 | — | — | — | 3 | 3 |' in table


@pytest.mark.javascript_integration
@pytest.mark.parametrize('same_line', [False, True])
@pytest.mark.parametrize('loop_first', [True, False])
def test_a_loop_and_a_literal_with_one_title_keep_their_own_verdicts(tmp_path, loop_first, same_line):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.common import declared_at
    from test_survival.js.stages.population import units
    loop = "for (const n of [1, 2]) { it(`case ${n}`, () => { require('../src/m.js').f(); throw new Error('loop'); }); }"
    literal = "it('case 1', () => {});"
    parts = [loop, literal] if loop_first else [literal, loop]
    text = "describe('A', () => {\n" + ('  ' + ' '.join(parts) + '\n' if same_line else ''.join(f'  {p}\n' for p in parts)) + "});\n"
    # A folder name with a space and parentheses: declaration positions are still read.
    root = tmp_path/'space (probe)'
    config = validate(javascript(project={'repo': str(root), 'language': 'javascript', 'build': 'npm'}))
    adapter = JavaScriptAdapter(root/'exp', config)
    base = adapter.root(1)
    (base/'src').mkdir(parents=True)
    (base/'src/m.js').write_text('exports.f = function () {\n  return 1;\n};\n')
    (base/'t').mkdir()
    (base/'t/a.test.js').write_text(text)
    run = adapter.run_tests(1, f'collide-{loop_first}-{same_line}', 'mocha', base, [base/'t/a.test.js'], ['src/m.js'], coverage=True)
    # The harness numbers the duplicate title in run order; the declaration position tells them apart.
    assert {i: u['state'] for i, u in run['units'].items()} == (
        {'t/a.test.js::A > case 1': 'fail', 't/a.test.js::A > case 2': 'fail', 't/a.test.js::A > case 1 #2': 'pass'}
        if loop_first else
        {'t/a.test.js::A > case 1': 'pass', 't/a.test.js::A > case 1 #2': 'fail', 't/a.test.js::A > case 2': 'fail'})
    assert all(u['line'] and u['column'] for u in run['units'].values())
    rows = declared_at(units('t/a.test.js', text), {'t/a.test.js': base/'t/a.test.js'}, 'mocha')
    methods = {m['id']: m for m in classify(rows, run)}
    assert (methods['t/a.test.js::A > case ${n}']['state'], methods['t/a.test.js::A > case ${n}']['instances']) == ('fail', 2)
    assert methods['t/a.test.js::A > case 1']['state'] == 'pass' and 'instances' not in methods['t/a.test.js::A > case 1']
    # Lines follow the verdicts: only the loop's tests ran the production function.
    assert methods['t/a.test.js::A > case ${n}']['lines'] and not methods['t/a.test.js::A > case 1']['lines']


@pytest.mark.javascript_integration
def test_a_declaration_that_moved_since_counting_keeps_its_verdict_and_lines(tmp_path):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.common import declared_at
    from test_survival.js.stages.population import units
    text = "describe('A', () => {\n  it('works', () => { require('../src/m.js').f(); });\n});\n"
    counted = units('t/a.test.js', text)
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    adapter = JavaScriptAdapter(tmp_path/'exp', config)
    base = adapter.root(1)
    (base/'src').mkdir(parents=True)
    (base/'src/m.js').write_text('exports.f = function () {\n  return 1;\n};\n')
    (base/'t').mkdir()
    # The file changed after counting: the declaration is one line lower now.
    (base/'t/a.test.js').write_text('// note\n' + text)
    run = adapter.run_tests(1, 'moved', 'mocha', base, [base/'t/a.test.js'], ['src/m.js'], coverage=True)
    assert counted[0]['line'] == 2 and run['units']['t/a.test.js::A > works']['line'] == 3
    [method] = classify(declared_at(counted, {'t/a.test.js': base/'t/a.test.js'}, 'mocha'), run)
    assert method['state'] == 'pass' and method['lines']


def test_tree_sitter_parsing_from_many_threads():
    pytest.importorskip('tree_sitter_javascript')
    from concurrent.futures import ThreadPoolExecutor
    from test_survival.js.generators import jsast
    text = ''.join(f"describe('s{n}', () => {{ it('t{n}', () => {{ assert.strictEqual({n}, {n}); }}); }});\n" for n in range(2000))
    with ThreadPoolExecutor(16) as pool:
        counts = list(pool.map(lambda _: len(jsast.tests(text)), range(64)))
    assert counts == [2000]*64


def _tool_checkout(path, chatmodel):
    (path/'src').mkdir(parents=True)
    (path/'src/chatmodel.ts').write_text(chatmodel)
    (path/'benchmark').mkdir()
    (path/'benchmark/run.js').write_text('')  # stands in for the compiled entry point
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(path)], check=True)
    subprocess.run(['git', '-C', str(path), 'remote', 'add', 'origin', 'https://user:s3cret@github.com/Hamjoon/testpilot2'], check=True)
    subprocess.run(['git', '-C', str(path), 'add', '-A'], check=True)
    subprocess.run(['git', '-C', str(path), '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 'tool'], check=True)
    return subprocess.check_output(['git', '-C', str(path), 'rev-parse', 'HEAD'], text=True).strip()


def test_testpilot_tool_is_built_unchanged_from_the_runtime_branch(tmp_path, monkeypatch):
    from test_survival.js.adapter import JavaScriptAdapter, JavaScriptError
    from test_survival.js.generators.testpilot import TestPilotJavaScript
    upstream = tmp_path/'upstream'
    _tool_checkout(upstream, 'const content = choice.message.content;\ncompletions.add(content);\n')
    fork = tmp_path/'fork'
    handled = 'const content = choice.message.content;\nif (content === null) { completions.add(""); }\n'
    commit = _tool_checkout(fork, handled)
    monkeypatch.setattr(JavaScriptAdapter, 'execute', lambda self, command, cwd, log, timeout: {'exit_code': 0, 'log': str(log)})
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}, generators=[
        {'name': 't', 'method': 'testpilot', 'impl': 'author-tool', 'tool_path': str(upstream)}]))
    # A build left by an earlier test-survival (patched in place, "changes" set) is not reused.
    target = tmp_path/'exp/work/js/testpilot/t/tool'
    (target/'benchmark').mkdir(parents=True)
    (target/'benchmark/run.js').write_text('')
    old = {'commit': subprocess.check_output(['git', '-C', str(upstream), 'rev-parse', 'HEAD'], text=True).strip(),
           'source_dirty': False, 'changes': ['skip response choices without text content']}
    (target/'survival-build.json').write_text(json.dumps(old))
    with pytest.raises(JavaScriptError, match='tool/testpilot2-runtime'):
        TestPilotJavaScript(tmp_path/'exp', config, config['generators'][0]).tool()
    config['generators'][0]['tool_path'] = str(fork)
    (target/'survival-build.json').write_text(json.dumps(dict(old, commit=commit)))
    tool, marker = TestPilotJavaScript(tmp_path/'exp', config, config['generators'][0]).tool()
    assert (tool/'src/chatmodel.ts').read_text() == handled
    assert marker['commit'] == commit and marker['origin'] == 'https://github.com/Hamjoon/testpilot2'
    assert not marker['source_dirty'] and 'changes' not in marker
    assert 's3cret' not in (tool/'survival-build.json').read_text()
    # The same clean checkout reuses its own build.
    again, cached = TestPilotJavaScript(tmp_path/'exp', config, config['generators'][0]).tool()
    assert cached == marker
    # More than one completion for a prompt needs the change that sends a request for each.
    several = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}, generators=[
        {'name': 't', 'method': 'testpilot', 'impl': 'author-tool', 'tool_path': str(fork), 'params': {'completions': 2}}]))
    with pytest.raises(JavaScriptError, match=r'one completion for a prompt whatever params.completions \(2\).*tool/testpilot2-runtime'):
        TestPilotJavaScript(tmp_path/'exp', several, several['generators'][0]).tool()
    each = tmp_path/'each'
    commit = _tool_checkout(each, handled+'export function checkNrCompletions(value) { return value; }\n')
    several['generators'][0]['tool_path'] = str(each)
    assert TestPilotJavaScript(tmp_path/'exp', several, several['generators'][0]).tool()[1]['commit'] == commit
    # model.request reaches testpilot2 through an environment variable only the runtime branch reads.
    fields = {'provider': {'quantizations': ['fp8']}}
    pinned = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}, model={'request': fields},
                                 generators=[{'name': 't', 'method': 'testpilot', 'impl': 'author-tool', 'tool_path': str(each)}]))
    with pytest.raises(JavaScriptError, match='cannot send the fields of model.request.*tool/testpilot2-runtime'):
        TestPilotJavaScript(tmp_path/'exp', pinned, pinned['generators'][0]).tool()
    reads = tmp_path/'reads'
    commit = _tool_checkout(reads, handled+'const extra = process.env.TESTPILOT_LLM_REQUEST_OPTIONS;\n')
    pinned['generators'][0]['tool_path'] = str(reads)
    generator = TestPilotJavaScript(tmp_path/'exp', pinned, pinned['generators'][0])
    assert generator.tool()[1]['commit'] == commit
    assert json.loads(generator.environment('k')['TESTPILOT_LLM_REQUEST_OPTIONS']) == fields
    plain = TestPilotJavaScript(tmp_path/'exp', config, config['generators'][0])
    assert 'TESTPILOT_LLM_REQUEST_OPTIONS' not in plain.environment('k')
    # The tool reads the variable itself, so one set where test-survival runs is not passed on: the tool
    # gets the fields of the experiment and no others, which is what the hash and the records say.
    monkeypatch.setenv('TESTPILOT_LLM_REQUEST_OPTIONS', '{"provider": {"quantizations": ["int4"]}}')
    assert 'TESTPILOT_LLM_REQUEST_OPTIONS' not in plain.environment('k')
    empty = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}, model={'request': {}},
                                generators=[{'name': 't', 'method': 'testpilot', 'impl': 'author-tool', 'tool_path': str(reads)}]))
    assert 'TESTPILOT_LLM_REQUEST_OPTIONS' not in TestPilotJavaScript(tmp_path/'exp', empty, empty['generators'][0]).environment('k')
    assert json.loads(generator.environment('k')['TESTPILOT_LLM_REQUEST_OPTIONS']) == fields
    # Other variables of that environment are passed on as before.
    monkeypatch.setenv('SURVIVAL_TEST_PASSED_ON', 'yes')
    assert plain.environment('k')['SURVIVAL_TEST_PASSED_ON'] == 'yes'


def test_javascript_testpilot_completions_are_checked_for_every_group():
    groups = lambda *counts: [{'name': f't{index}', 'method': 'testpilot', 'impl': 'author-tool', 'tool_path': '/tp',
                               'params': {'completions': count}} for index, count in enumerate(counts)]
    assert [g['params']['completions'] for g in validate(javascript(generators=groups(2, 100)))['generators']] == [2, 100]
    # The configuration is refused whole, before any group is generated or archived.
    with pytest.raises(ConfigError, match=r'generators\[1\]\.params\.completions: must be <= 100 for JavaScript TestPilot'):
        validate(javascript(generators=groups(2, 101)))


def test_testpilot_origin_is_recorded_without_credentials():
    from test_survival.js.generators.testpilot import repository
    assert repository('https://user:s3cret@github.com/Hamjoon/testpilot2.git?x=1#f') == 'https://github.com/Hamjoon/testpilot2.git'
    assert repository('git@github.com:Hamjoon/testpilot2.git') == 'git@github.com:Hamjoon/testpilot2.git'
    assert repository('/opt/tools/testpilot2') == '/opt/tools/testpilot2'


def test_testpilot_tool_refuses_a_checkout_git_cannot_read(tmp_path, monkeypatch):
    from test_survival.js.adapter import JavaScriptAdapter, JavaScriptError
    from test_survival.js.generators.testpilot import TestPilotJavaScript
    handled = 'const content = choice.message.content;\nif (content === null) { completions.add(""); }\n'
    monkeypatch.setattr(JavaScriptAdapter, 'execute', lambda self, command, cwd, log, timeout: {'exit_code': 0, 'log': str(log)})
    export = tmp_path/'export'  # the tool's files without .git
    (export/'src').mkdir(parents=True)
    (export/'src/chatmodel.ts').write_text(handled)
    broken = tmp_path/'broken'  # HEAD resolves, but git status fails on the unreadable index
    _tool_checkout(broken, handled)
    (broken/'.git/index').write_bytes(b'not an index')
    for source, what in ((export, 'rev-parse HEAD'), (broken, 'status')):
        config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}, generators=[
            {'name': 't', 'method': 'testpilot', 'impl': 'author-tool', 'tool_path': str(source)}]))
        with pytest.raises(JavaScriptError, match=f'git {what}'):
            TestPilotJavaScript(tmp_path/'exp', config, config['generators'][0]).tool()
    # A checkout without an origin remote still builds, with an empty origin.
    local = tmp_path/'local'
    _tool_checkout(local, handled)
    subprocess.run(['git', '-C', str(local), 'remote', 'remove', 'origin'], check=True)
    config['generators'][0]['tool_path'] = str(local)
    _, marker = TestPilotJavaScript(tmp_path/'exp', config, config['generators'][0]).tool()
    assert marker['origin'] == '' and marker['commit']


def test_a_checkout_is_put_back_as_its_build_left_it(tmp_path):
    from test_survival.config import CHECKOUT_RULE
    from test_survival.io import read_json, write_json
    from test_survival.js.adapter import GENERATED_DIR, JavaScriptAdapter, JavaScriptError
    repo = tmp_path/'repo'
    for folder in ('src', 'bin', 'data', 'test'):
        (repo/folder).mkdir(parents=True)
    (repo/'src/a.js').write_text('a\n')
    (repo/'src/b.js').write_text('b\n')
    (repo/'bin/run').write_text('#!/bin/sh\n')
    (repo/'bin/run').chmod(0o755)
    (repo/'data/x.txt').write_text('x\n')
    (repo/'test/t.js').write_text('t\n')
    os.symlink('src/a.js', repo/'link')
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
    subprocess.run(['git', '-C', str(repo), 'add', '-A'], check=True)
    subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 't'], check=True)
    sha = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
    config = validate(javascript(project={'repo': str(repo), 'language': 'javascript', 'build': 'npm'}))
    adapter = JavaScriptAdapter(tmp_path/'exp', config)
    root = adapter.checkout(1, sha)
    # What a build adds: an output the repository does not hold, and dependencies.
    (root/'dist').mkdir()
    (root/'dist/out.js').write_text('built\n')
    (root/'node_modules/dep').mkdir(parents=True)
    record = adapter.snapshot_tree(1)
    assert record['files']['src/a.js']['git'] and not record['files']['dist/out.js']['git']
    kept = adapter.work/'checkout-records/1-kept'
    assert sorted(p.relative_to(kept).as_posix() for p in kept.rglob('*') if p.is_file()) == ['dist/out.js']
    assert adapter.restore_tree(1) == []

    def tree():
        return {p.relative_to(root).as_posix(): (os.readlink(p) if p.is_symlink() else p.read_text(), p.lstat().st_mode)
                for p in sorted(root.rglob('*')) if p.is_symlink() or p.is_file()}

    before = tree()
    (root/'src/a.js').unlink()                       # a file of the package removed
    (root/'src/b.js').write_text('changed\n')        # replaced
    (root/'src/new.js').write_text('new\n')          # added
    (root/'tmp/deep').mkdir(parents=True)
    (root/'tmp/deep/x').write_text('x\n')            # a folder added
    shutil.rmtree(root/'data')
    (root/'data').write_text('a file where a folder was\n')
    (root/'dist/out.js').write_text('other\n')       # a build output replaced
    (root/'bin/run').chmod(0o644)
    (root/'link').unlink()
    os.symlink('src/b.js', root/'link')
    # Where a run may write: inside an installed package, placed generated files, the developer test folder.
    (root/'node_modules/dep/written.js').write_text('w\n')
    (root/GENERATED_DIR/'g').mkdir(parents=True)
    (root/GENERATED_DIR/'g/x.test.js').write_text('g\n')
    (root/'test/t.js').write_text('placed developer tests\n')
    assert adapter.restore_tree(1) == ['bin/run', 'data', 'data/x.txt', 'dist/out.js', 'link', 'src/a.js', 'src/b.js',
                                       'src/new.js', 'tmp/', 'tmp/deep/x']
    after = tree()
    for left in ('node_modules/dep/written.js', GENERATED_DIR+'/g/x.test.js'):
        assert after.pop(left)[0] in ('w\n', 'g\n')
    assert after.pop('test/t.js')[0] == 'placed developer tests\n'
    before.pop('test/t.js')
    assert after == before
    assert adapter.restore_tree(1) == []
    # The same content written again is no change, and is not looked at twice.
    (root/'src/a.js').write_text('a\n')
    assert adapter.restore_tree(1) == []
    # Another process finds the record: a run that was stopped before it put the tree back is made up for.
    (root/'src/a.js').unlink()
    assert JavaScriptAdapter(tmp_path/'exp', config).restore_tree(1) == ['src/a.js']
    assert (root/'src/a.js').read_text() == 'a\n'
    # What a run installs is removed (a test that installs the package it could not load), in a folder of the
    # checkout and in an install that checkouts share by a link; tools' own dot folders are left.
    for made in ('added', '@scope/added', '.bin/added', '.cache/tool'):
        (root/'node_modules'/made).mkdir(parents=True)
    (root/'sub/node_modules/other').mkdir(parents=True)
    assert adapter.restore_tree(1) == ['node_modules/.bin/added', 'node_modules/@scope/added', 'node_modules/added',
                                       'sub/', 'sub/node_modules/']
    assert sorted(p.name for p in (root/'node_modules').iterdir()) == ['.bin', '.cache', '@scope', 'dep']
    shutil.rmtree(root/'node_modules/dep')
    assert adapter.restore_tree(1) == ['node_modules/dep (removed, not put back)']
    shutil.rmtree(root/'node_modules')
    store = tmp_path/'store/node_modules'
    (store/'dep').mkdir(parents=True)
    os.symlink(store, root/'node_modules')
    adapter.snapshot_tree(1)
    (root/'node_modules/installed').mkdir()
    (root/'node_modules/installed/index.js').write_text('i\n')
    assert adapter.restore_tree(1) == ['node_modules/installed'] and sorted(p.name for p in store.iterdir()) == ['dep']
    # A shared install says what it installed before any checkout is linked to it: what a test at another
    # commit installed into it before this checkout was built is not taken for a dependency.
    (store/'early').mkdir()
    write_json(store.parent/'complete.json', dict(installed=['dep']))
    assert adapter.snapshot_tree(1)['dependencies'] == {'node_modules': ['dep']}
    assert adapter.restore_tree(1) == ['node_modules/early'] and sorted(p.name for p in store.iterdir()) == ['dep']
    (root/'node_modules').unlink()
    (root/'node_modules/own').mkdir(parents=True)
    assert adapter.restore_tree(1) == ['node_modules']
    assert os.readlink(root/'node_modules') == str(store) and adapter.restore_tree(1) == []
    # A checkout without a record of the tree its build left (an earlier version built it, and its runs may
    # have left anything in it) is not taken as it is: it is extracted and built again before it is used.
    record = adapter.work/'checkout-records/1-tree.json'
    for legacy in (None, dict(read_json(record), rule='restored-after-each-run')):
        adapter = JavaScriptAdapter(tmp_path/'exp', config)
        adapter.install = lambda index, root: dict(exit_code=0, cached=True)
        adapter.forget_tree(1)
        if legacy:
            write_json(record, legacy)
        (root/'src/a.js').unlink()
        (root/'src/left.js').write_text('left by a test of the earlier version\n')
        assert adapter.restore_tree(1) == [] and read_json(record)['rule'] == CHECKOUT_RULE
        assert (root/'src/a.js').read_text() == 'a\n' and not (root/'src/left.js').exists()
        assert read_json(tmp_path/'exp/results/builds/1.json')['build'] == 'ok'
    # A test is placed after that, never before: placing looks for the record too.
    adapter = JavaScriptAdapter(tmp_path/'exp', config)
    adapter.install = lambda index, root: dict(exit_code=0, cached=True)
    adapter.runtime = lambda: tmp_path/'runtime'
    adapter.link_modules = lambda folder, root, sources: None
    adapter.forget_tree(1)
    (root/'src/left.js').write_text('left\n')
    base, placed = adapter.place_generated(1, 'g', {'x.test.js': repo/'test/t.js'})
    assert placed['x.test.js'].is_file() and not (root/'src/left.js').exists() and adapter.restore_tree(1) == []
    # A build that fails leaves no record, and says so.
    adapter.forget_tree(1)
    adapter.install = lambda index, root: dict(exit_code=1, log='results/js-logs/1-install.log')
    with pytest.raises(JavaScriptError, match='building it again failed'):
        adapter.restore_tree(1)
    adapter.release(1)
    assert not (adapter.work/'checkout-records/1-tree.json').exists() and not kept.exists()


def test_a_folder_above_the_placed_developer_tests_is_not_removed_with_what_a_run_added(tmp_path):
    from test_survival.js.adapter import JavaScriptAdapter
    repo = tmp_path/'repo'
    (repo/'src').mkdir(parents=True)
    (repo/'src/a.js').write_text('a\n')
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
    subprocess.run(['git', '-C', str(repo), 'add', '-A'], check=True)
    subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 't'], check=True)
    sha = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
    config = validate(javascript(project={'repo': str(repo), 'language': 'javascript', 'build': 'npm'},
                                 javascript={'test_dir': 'tests/unit/cases'}))
    adapter = JavaScriptAdapter(tmp_path/'exp', config)
    # The commit has no tests folder any more; the developer tests of t are placed where they were at t.
    root = adapter.checkout(1, sha)
    adapter.snapshot_tree(1)
    (root/'tests/unit/cases').mkdir(parents=True)
    (root/'tests/unit/cases/a.test.js').write_text('placed\n')
    assert adapter.restore_tree(1) == []
    # What a run adds beside them goes; the folders above the placed tests and the tests stay.
    (root/'tests/written.js').write_text('w\n')
    (root/'tests/unit/tmp/deep').mkdir(parents=True)
    (root/'tests/unit/tmp/deep/x').write_text('x\n')
    (root/'tests/other').mkdir()
    assert adapter.restore_tree(1) == ['tests/other/', 'tests/unit/tmp/', 'tests/unit/tmp/deep/x', 'tests/written.js']
    assert sorted(p.relative_to(root).as_posix() for p in (root/'tests').rglob('*')) == [
        'tests/unit', 'tests/unit/cases', 'tests/unit/cases/a.test.js']
    assert adapter.restore_tree(1) == []


REMOVING = """const assert = require('assert');
const fs = require('fs');
const path = require('path');
describe('writes into the package', function () {
  it('removes a file of the package', function () {
    const folder = path.dirname(require.resolve('tiny-stats/src/stats.js'));
    fs.writeFileSync(path.join(folder, 'extra.js'), 'module.exports = 1;');
    fs.unlinkSync(path.join(folder, 'stats.js'));
    assert.ok(!fs.existsSync(path.join(folder, 'stats.js')));
  });
});
"""


@pytest.mark.javascript_integration
def test_a_generated_file_that_removes_a_file_of_the_package_does_not_fail_the_files_after_it(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival import config as cfg
    from test_survival.config import CHECKOUT_RULE, STAGES, stage_inputs
    from test_survival.io import read_json
    from test_survival.model import openrouter
    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, '')
    data = json.loads((exp/'experiment.yaml').read_text())
    data['generators'][0]['params']['prompts'] = ['CoT', 'ZSL']
    (exp/'experiment.yaml').write_text(json.dumps(data))
    config = cfg.load(exp)
    assert {s for s in STAGES if stage_inputs(config, s).get('checkout_rule') == CHECKOUT_RULE} == {'survive', 'cover', 'report'}

    def fake_send(self, directory, body, prompt, key):
        # The CoT file runs first and removes the module the ZSL file's test calls.
        text = '###Test START##\n'+(REMOVING if 'CoT' in directory.parts else NEEDING % "'tiny-stats'")+'###Test END##'
        (directory/'response.md').write_text(text)
        return dict(status='ok', http_status=200), text

    monkeypatch.setattr(openrouter.OpenRouter, '_send', fake_send)
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    with (exp/'results/survival.csv').open() as stream:
        rows = list(csv.DictReader(stream))
    assert [(r['dev_alive'], r['ouedraogo_alive']) for r in rows if r['evaluated'] == 'yes'] == [('2', '2'), ('1', '2')]
    for index in (0, 2):
        raw = read_json(exp/f'results/raw/{index}-ouedraogo.json')
        assert [m['state'] for m in raw['methods']] == ['pass', 'pass']
        assert [(e['file'].split('/')[-2], e['paths']) for e in raw['restored']] == [('CoT', ['src/extra.js', 'src/stats.js'])]
        assert 'restored' not in read_json(exp/f'results/raw/{index}-dev.json')
        root = exp/'work/js/checkouts'/str(index)
        assert (root/'src/stats.js').is_file() and not (root/'src/extra.js').exists()
    # A run that was stopped after the test removed the file and before it was put back, with the developer
    # rows saved: the checkout is put back before the production files are listed from it, so the rows
    # measured then cover the same lines as those of the run that was not stopped, and say what was put back.
    coverage = (exp/'results/coverage-t.md').read_text()
    lines = {index: [m['lines'] for m in read_json(exp/f'results/raw/{index}-ouedraogo.json')['methods']] for index in (0, 2)}
    assert all(any(lines[index]) for index in lines)
    for index in (0, 2):
        for saved in (exp/'results/raw').glob(f'{index}-ouedraogo.json*'):
            saved.unlink()
        root = exp/'work/js/checkouts'/str(index)
        (root/'src/extra.js').write_text('module.exports = 1;')
        (root/'src/stats.js').unlink()
    for stage in ('survive', 'cover', 'report'):
        assert pipeline.run(exp, config, stage=stage, force=True, no_panel=True, no_progress=True) == [stage]
    for index in (0, 2):
        raw = read_json(exp/f'results/raw/{index}-ouedraogo.json')
        assert [m['state'] for m in raw['methods']] == ['pass', 'pass'] and [m['lines'] for m in raw['methods']] == lines[index]
        assert [(e['file'] and e['file'].split('/')[-2], e['paths']) for e in raw['restored']] == [
            (None, ['src/extra.js', 'src/stats.js']), ('CoT', ['src/extra.js', 'src/stats.js'])]
        assert 'restored' not in read_json(exp/f'results/raw/{index}-dev.json')
    assert (exp/'results/coverage-t.md').read_text() == coverage


@pytest.mark.javascript_integration
def test_an_experiment_measured_before_checkouts_were_put_back_is_built_and_measured_again(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival import config as cfg
    from test_survival.io import read_json, write_json
    from test_survival.js import common
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.model import openrouter
    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, '')
    data = json.loads((exp/'experiment.yaml').read_text())
    data['generators'][0]['params']['prompts'] = ['CoT', 'ZSL']
    (exp/'experiment.yaml').write_text(json.dumps(data))
    config = cfg.load(exp)

    def fake_send(self, directory, body, prompt, key):
        text = '###Test START##\n'+(REMOVING if 'CoT' in directory.parts else NEEDING % "'tiny-stats'")+'###Test END##'
        (directory/'response.md').write_text(text)
        return dict(status='ok', http_status=200), text

    def alive():
        with (exp/'results/survival.csv').open() as stream:
            return [(r['dev_alive'], r['ouedraogo_alive']) for r in csv.DictReader(stream) if r['evaluated'] == 'yes']

    monkeypatch.setattr(openrouter.OpenRouter, '_send', fake_send)
    # The version before runs the removing test in every checkout and leaves them so.
    before_checkouts_were_put_back(monkeypatch, exp, config, pipeline)
    stores = sorted((exp/'work/js/node-modules').glob('*/complete.json'))
    assert stores and alive() == [('2', '1'), ('1', '1')]
    for index in (0, 2):
        root = exp/'work/js/checkouts'/str(index)
        assert not (root/'src/stats.js').exists() and (root/'src/extra.js').is_file()
    # This version: what is in those checkouts is not taken for what their builds left. They are extracted
    # and built again, every group is measured again, and no row of the version before is used.
    assert pipeline.run(exp, cfg.load(exp), no_panel=True, no_progress=True) == ['survive', 'cover', 'report']
    assert alive() == [('2', '2'), ('1', '2')]
    log = (exp/'state/log.txt').read_text()
    for index in (0, 2):
        assert f'checkout {index}: the tree its build left is not on record; it is extracted and built again' in log
        raw = read_json(exp/f'results/raw/{index}-ouedraogo.json')
        assert [m['state'] for m in raw['methods']] == ['pass', 'pass']
        assert [(e['file'].split('/')[-2], e['paths']) for e in raw['restored']] == [('CoT', ['src/extra.js', 'src/stats.js'])]
        assert 'restored' not in read_json(exp/f'results/raw/{index}-dev.json')
        root = exp/'work/js/checkouts'/str(index)
        assert (root/'src/stats.js').is_file() and not (root/'src/extra.js').exists()
    assert all('installed' in read_json(store) for store in stores)


def before_checkouts_were_put_back(monkeypatch, exp, config, pipeline):
    """Run an experiment to its end as the version before did, and leave what it left.

    No tree is recorded, nothing is put back, an install does not say what it
    installed, and no stage or saved row is of this rule.
    """
    from test_survival import config as cfg
    from test_survival.io import read_json, write_json
    from test_survival.js import common
    from test_survival.js.adapter import JavaScriptAdapter
    with monkeypatch.context() as before:
        before.setattr(cfg, 'CHECKOUT_RULE', 'before')
        before.setattr(common, 'CHECKOUT_RULE', 'before')
        before.setattr(JavaScriptAdapter, '_tree', lambda self, index: None)
        before.setattr(JavaScriptAdapter, 'snapshot_tree', lambda self, index: None)
        before.setattr(JavaScriptAdapter, 'recorded', lambda self, index: dict(files={}))
        before.setattr(JavaScriptAdapter, 'restore_tree', lambda self, index: [])
        assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    for store in (exp/'work/js/node-modules').glob('*/complete.json'):
        write_json(store, {k: v for k, v in read_json(store).items() if k != 'installed'})
    for index in (0, 2):
        assert not (exp/f'work/js/checkout-records/{index}-tree.json').exists()


# `sum` passes at t. `mean of nothing` fails at t (mean throws) and passes at the last commit,
# where it runs the changed line (return 0).
GENERATED_FAILING_AT_T = (GENERATED.rstrip()[:-len('});')]
                          + "  it('mean of nothing', function () { assert.strictEqual(tiny_stats.mean([]), 0); });\n});\n")


@pytest.mark.javascript_integration
def test_a_generated_test_failing_at_t_is_counted_at_t_and_an_earlier_experiment_is_aggregated_again(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival import config as cfg
    from test_survival.io import read_csv, read_json, write_json
    from test_survival.js.stages import survive
    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, GENERATED_FAILING_AT_T)
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'

    def results():
        at_t = [(r['group'], r['id'].split('::')[-1], r['state']) for r in read_csv(exp/'results/tests-at-t.csv')]
        curve = [(r['dev_alive'], r['ouedraogo_alive'], r['ouedraogo_recovered']) for r in read_csv(exp/'results/survival.csv')]
        changed = read_csv(exp/'results/changed-lines.csv')[-1]
        pairs = sorted((r['index'], r['group'], r['id'].split('::')[-1]) for r in read_csv(exp/'results/per-test-changed-lines.csv'))
        return at_t, curve, (changed['all_executable'], changed['all_dev_covered'], changed['all_ouedraogo_covered']), pairs

    expected = ([('dev', 'mean > averages', 'pass'), ('dev', 'mean > rejects empty input', 'pass'),
                 ('ouedraogo', "sum > doesn't drop items", 'pass'), ('ouedraogo', 'sum > mean of nothing', 'fail')],
                # The generated group is `sum` alone: the test that passes at the last commit is not a recovery.
                [('2', '1', '0'), ('2', '1', '0'), ('1', '1', '0')],
                # It runs the changed line there, which is still no line of its group.
                ('1', '1', '0'),
                [('2', 'dev', 'mean > averages'), ('2', 'dev', 'mean > rejects empty input'), ('2', 'ouedraogo', "sum > doesn't drop items")])
    assert results() == expected
    late = read_json(exp/'results/raw/2-ouedraogo.json')['methods'][1]
    assert (late['id'].split('::')[-1], late['state']) == ('sum > mean of nothing', 'pass') and ['src/stats.js', 3] in late['lines']
    assert read_json(exp/'results/passing-at-t.json')['ouedraogo'] == [r['id'] for r in read_json(exp/'results/frozen-denominators.json')['ouedraogo'][:1]]
    table = (exp/'results/tests-at-t.md').read_text()
    assert '| ouedraogo | 2 | 1 (50.0%) | 1 (50.0%) | 0 | 0 | 0 | 1 | 0 |' in table
    assert '[Tests at t](results/tests-at-t.md)' in (exp/'README.md').read_text()
    assert 'Passing at t (denominators): dev=2, ouedraogo=1' in pipeline.status(exp, config)

    # An experiment finished while every frozen test stayed in the denominator, whose work folder
    # was removed since: survive, cover and report are aggregated again from the saved rows. No
    # test runs, and the checkouts cover reads the sources from are built again.
    raw = {p.name: p.read_bytes() for p in (exp/'results/raw').iterdir()}
    for stage in ('survive', 'cover', 'report'):
        write_json(exp/f'state/{stage}.json', dict(read_json(exp/f'state/{stage}.json'), config_hash='whole-frozen'))
    for name in ('passing-at-t.json', 'tests-at-t.csv', 'tests-at-t.md'):
        (exp/'results'/name).unlink()
    shutil.rmtree(exp/'work')
    from test_survival.js.adapter import JavaScriptAdapter
    monkeypatch.setattr(JavaScriptAdapter, '_recorded', JavaScriptAdapter._recorded.adapter)
    config = cfg.load(exp)
    assert 'survive    stale' in pipeline.status(exp, config)
    with monkeypatch.context() as saved_rows:
        saved_rows.setattr(survive, 'run_group', lambda *args, **kwargs: pytest.fail('a saved row was measured again'))
        assert pipeline.run(exp, config, no_panel=True, no_progress=True) == ['survive', 'cover', 'report']
    assert {p.name: p.read_bytes() for p in (exp/'results/raw').iterdir()} == raw
    assert results() == expected
    log = (exp/'state/log.txt').read_text()
    assert all(f'checkout {index}: it is no longer under work/; it is extracted and built again' in log for index in (0, 2))
    assert read_json(exp/'results/builds/2.json')['build'] == 'ok' and (exp/'work/js/checkouts/2/src/stats.js').is_file()

    # The group is generated again: other tests, and one more. Until survive has run them, the
    # saved curve keeps the denominators it was aggregated with, for the group generated again
    # and for the group left as it was, and the new frozen counts are shown beside them.
    from test_survival.dashboard.build import unified
    from test_survival.denominators import passing_at_t
    from test_survival.model import openrouter
    other = (GENERATED_FAILING_AT_T.replace("describe('sum'", "describe('total'").rstrip()[:-len('});')]
             + "  it('adds', function () { assert.strictEqual(tiny_stats.sum([2, 2]), 4); });\n});\n")

    def other_tests(self, directory, body, prompt, key):
        text = '###Test START##\n'+other+'###Test END##'
        (directory/'response.md').write_text(text)
        return dict(status='ok', http_status=200), text

    def saved():
        card = unified(exp)
        return card['denominators'], {g: (rows[0]['alive'], rows[-1]['alive']) for g, rows in card['groups'].items()}

    monkeypatch.setattr(openrouter.OpenRouter, '_send', other_tests)
    before = read_json(exp/'results/passing-at-t.json')
    assert saved() == ({'dev': 2, 'ouedraogo': 1}, {'dev': (2, 1), 'ouedraogo': (1, 1)})
    assert pipeline.run(exp, config, stage='generate', group='ouedraogo', force=True, no_panel=True, no_progress=True)[-1] == 'generate'
    config = cfg.load(exp)
    again = [r['id'] for r in read_json(exp/'results/frozen-denominators.json')['ouedraogo']]
    assert len(again) == 3 and not set(again) & set(before['ouedraogo'])
    assert passing_at_t(exp, config) is None and read_json(exp/'results/passing-at-t.json') == before
    status = pipeline.status(exp, config)
    assert 'survive    stale' in status or 'survive    pending' in status
    assert 'Frozen methods: dev=2, ouedraogo=3' in status
    assert 'Passing at t (denominators, of the methods frozen when survive last ran): dev=2, ouedraogo=1' in status
    assert 'Passing at the last index: dev=1, ouedraogo=1' in status
    assert saved() == ({'dev': 2, 'ouedraogo': 1}, {'dev': (2, 1), 'ouedraogo': (1, 1)})
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    assert read_json(exp/'results/passing-at-t.json') == dict(before, ouedraogo=[again[0], again[2]])
    assert 'Passing at t (denominators): dev=2, ouedraogo=2' in pipeline.status(exp, config)
    assert saved() == ({'dev': 2, 'ouedraogo': 2}, {'dev': (2, 1), 'ouedraogo': (2, 2)})


def alive_rows(exp):
    with (exp/'results/survival.csv').open() as stream:
        return [(r['dev_alive'], r['ouedraogo_alive']) for r in csv.DictReader(stream) if r['evaluated'] == 'yes']


@pytest.mark.javascript_integration
def test_a_commit_whose_build_fails_when_it_is_built_again_is_not_left_out(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival import config as cfg
    from test_survival.io import read_json
    from test_survival.js.adapter import JavaScriptAdapter, JavaScriptError
    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, GENERATED)
    before_checkouts_were_put_back(monkeypatch, exp, config, pipeline)
    assert alive_rows(exp) == [('2', '1'), ('1', '1')]
    first = read_json(exp/'results/builds/2.json')
    install, failed = JavaScriptAdapter.install, []

    def fails_once(self, index, root):
        if index == 2 and not failed:
            failed.append(index)
            (self.exp/'results/js-logs/2-install.log').write_text('the registry did not answer\n')
            return dict(exit_code=1, log='results/js-logs/2-install.log')
        return install(self, index, root)

    monkeypatch.setattr(JavaScriptAdapter, 'install', fails_once)
    # The build of the last commit fails once while this version builds it again. The run stops, the
    # record of the build prepare made stays, and no survival table is written without the commit.
    config = cfg.load(exp)
    with pytest.raises(JavaScriptError, match='building it again failed'):
        pipeline.run(exp, config, no_panel=True, no_progress=True)
    assert failed == [2] and read_json(exp/'results/builds/2.json') == first
    assert read_json(exp/'results/js-logs/2-rebuild.json')['build'] == 'fail'
    assert read_json(exp/'state/survive.json').get('status') != 'completed'
    # The next run builds it again and measures it; nothing has to be forced.
    assert pipeline.run(exp, config, no_panel=True, no_progress=True) == ['survive', 'cover', 'report']
    assert alive_rows(exp) == [('2', '1'), ('1', '1')]
    assert read_json(exp/'results/builds/2.json')['build'] == 'ok' and not (exp/'results/js-logs/2-rebuild.json').exists()
    assert [m['state'] for m in read_json(exp/'results/raw/2-dev.json')['methods']] == ['pass', 'fail']


@pytest.mark.javascript_integration
def test_developer_tests_wait_for_the_dependencies_of_t_while_t_is_built_again(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    import time
    from test_survival import config as cfg
    from test_survival.io import read_json
    from test_survival.js.adapter import JavaScriptAdapter
    helper = {'name': 'anchor-helper', 'version': '1.0.0', 'main': 'index.js'}

    def first(repo):
        # A development dependency that only t has, and that the developer tests of t load.
        (repo/'helper').mkdir()
        (repo/'helper/package.json').write_text(json.dumps(helper))
        (repo/'helper/index.js').write_text('module.exports = () => 2;\n')
        (repo/'package.json').write_text(json.dumps({**PACKAGE, 'devDependencies': {'anchor-helper': 'file:./helper'}}))

    def last(repo):
        shutil.rmtree(repo/'helper')
        (repo/'package.json').write_text(json.dumps(PACKAGE))
        (repo/'src/stats.js').write_text(SOURCE_V2)

    dev = DEV_TEST.replace('const stats', 'const two = require("anchor-helper");\nconst stats').replace(
        'stats.mean([1, 3]), 2)', 'stats.mean([1, 3]), two())')
    assert 'anchor-helper' in dev and 'two())' in dev
    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, GENERATED, dev_tests={'mean.test.js': dev},
                                                  first=first, last=last, runner={'workers': {'survive': 4}})
    before_checkouts_were_put_back(monkeypatch, exp, config, pipeline)
    assert alive_rows(exp) == [('2', '1'), ('1', '1')]
    install = JavaScriptAdapter.install

    def slow_at_t(self, index, root):
        # The last commit is ready long before the dependencies of t are installed again.
        if index == 0:
            time.sleep(1.5)
        return install(self, index, root)

    monkeypatch.setattr(JavaScriptAdapter, 'install', slow_at_t)
    assert pipeline.run(exp, cfg.load(exp), no_panel=True, no_progress=True) == ['survive', 'cover', 'report']
    assert alive_rows(exp) == [('2', '1'), ('1', '1')]
    raw = read_json(exp/'results/raw/2-dev.json')
    assert [(m['state'], 'anchor-helper' in m.get('message', '')) for m in raw['methods']] == [('pass', False), ('fail', False)]
    # Placed tests whose link to a dependency of t leads nowhere are placed again, not used as they are.
    adapter = JavaScriptAdapter(exp, cfg.load(exp))
    link = exp/'work/js/checkouts/2/test/node_modules/anchor-helper'
    assert link.exists() and read_json(exp/'work/js/checkouts/2/.survival-dev-tests.json')['links'] == ['anchor-helper']
    link.unlink()
    adapter.place_dev_tests(2)
    assert link.exists()
    # So are tests placed while t had no dependencies at all.
    marker = exp/'work/js/checkouts/2/.survival-dev-tests.json'
    marker.write_text(json.dumps(dict(read_json(marker), links=[])))
    link.unlink()
    adapter.place_dev_tests(2)
    assert link.exists() and read_json(marker)['links'] == ['anchor-helper']


@pytest.mark.javascript_integration
def test_developer_tests_run_at_a_commit_that_no_longer_has_the_folder_above_their_folder(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.io import read_json

    def last(repo):
        # The whole tests folder goes; the source only gets a comment.
        shutil.rmtree(repo/'tests')
        (repo/'src/stats.js').write_text('// the same functions\n'+SOURCE_V1)

    exp, config, repo, pipeline = tiny_experiment(
        tmp_path, monkeypatch, GENERATED, dev_tests={'mean.test.js': DEV_TEST.replace('"../index.js"', '"tiny-stats"')},
        test_dir='tests/unit', last=last, javascript={'dev_runner': 'mocha', 'test_dir': 'tests/unit'})
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    with (exp/'results/survival.csv').open() as stream:
        rows = list(csv.DictReader(stream))
    assert [(r['dev_alive'], r['ouedraogo_alive']) for r in rows if r['evaluated'] == 'yes'] == [('2', '1'), ('2', '1')]
    raw = read_json(exp/'results/raw/2-dev.json')
    assert [m['state'] for m in raw['methods']] == ['pass', 'pass'] and 'restored' not in raw
    assert (exp/'work/js/checkouts/2/tests/unit/mean.test.js').is_file()


@pytest.mark.javascript_integration
def test_developer_tests_keep_the_modules_their_folder_has_in_the_repository(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival import config as cfg
    from test_survival.io import read_json
    from test_survival.js.adapter import JavaScriptAdapter
    from test_survival.js.stages.prepare import freeze_dev_tests
    kept = {
        # Loaded by name from a test file. Its own require is the import_rewrite key, and is not a test's.
        'test/node_modules/two/index.js': 'const two = require("../index.js");\nmodule.exports = () => two;\n',
        'test/node_modules/index.js': 'module.exports = 2;\n',
        # In a scope folder, beside which a dependency of t of the same scope is linked.
        'test/node_modules/@helpers/kept/index.js': 'module.exports = () => "kept";\n',
        # Below the test folder, found from a file beside it.
        'test/fixtures/node_modules/inner/index.js': 'module.exports = () => 3;\n',
        'test/fixtures/load.js': 'module.exports = require("inner");\n',
    }

    def first(repo):
        (repo/'other').mkdir()
        (repo/'other/package.json').write_text(json.dumps({'name': '@helpers/other', 'version': '1.0.0', 'main': 'index.js'}))
        (repo/'other/index.js').write_text('module.exports = () => "other";\n')
        (repo/'package.json').write_text(json.dumps({**PACKAGE, 'devDependencies': {'@helpers/other': 'file:./other'}}))
        for path, text in kept.items():
            (repo/path).parent.mkdir(parents=True, exist_ok=True)
            (repo/path).write_text(text)

    dev = '''const assert = require("assert");
const stats = require("../index.js");
const two = require("two");
describe("mean", function () {
  it("averages", function () { assert.strictEqual(stats.mean([1, 3]), two()); });
  it("rejects empty input", function () { assert.throws(() => stats.mean([])); });
  it("loads the modules of its folder", function () {
    assert.deepStrictEqual([require("@helpers/kept")(), require("@helpers/other")(), require("./fixtures/load.js")()],
      ["kept", "other", 3]);
  });
});
'''
    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, GENERATED, dev_tests={'mean.test.js': dev}, first=first)
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    modules = sorted(path[len('test/'):] for path in kept if 'node_modules' in path)
    record = read_json(exp/'dev/js-tests-t.json')
    assert (record['modules'], record['replaced'], record['files']) == (modules, [], ['mean.test.js'])
    assert record['rewrites'] == {'mean.test.js': 1}
    assert (exp/'dev/js-tests-t/node_modules/two/index.js').read_text() == kept['test/node_modules/two/index.js']
    # All three pass at t; at the last commit only the test of the changed function fails.
    assert alive_rows(exp) == [('3', '1'), ('2', '1')]
    assert [m['state'] for m in read_json(exp/'results/raw/2-dev.json')['methods']] == ['pass', 'fail', 'pass']
    # The kept modules are folders; the dependency of t and the package are linked beside them.
    placed = exp/'work/js/checkouts/2/test/node_modules'
    marker = exp/'work/js/checkouts/2/.survival-dev-tests.json'
    assert (placed/'@helpers/kept').is_dir() and not (placed/'@helpers/kept').is_symlink() and not (placed/'two').is_symlink()
    assert (placed/'@helpers/other').is_symlink() and (placed/'tiny-stats').is_symlink()
    assert read_json(marker)['links'] == ['@helpers/other']
    # Tests placed so are used again as they are.
    adapter = JavaScriptAdapter(exp, cfg.load(exp))
    before = marker.stat().st_mtime_ns
    adapter.place_dev_tests(2)
    assert marker.stat().st_mtime_ns == before
    # What is in such a folder of the checkout without being the commit's (an install made it) is not frozen,
    # and what the commit keeps there is frozen again from a checkout whose test folder holds the placed tests.
    installed = exp/'work/js/checkouts/0/test/node_modules/installed'
    installed.mkdir()
    (installed/'index.js').write_text('module.exports = 1;\n')
    sha = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'v1'], text=True).strip()
    assert freeze_dev_tests(exp, cfg.load(exp), adapter, sha)['modules'] == modules
    frozen = exp/'dev/js-tests-t'
    assert sorted(p.relative_to(frozen).as_posix() for p in frozen.rglob('*') if p.is_file() and 'node_modules' in p.parts) == modules
    assert not (frozen/'node_modules/installed').exists() and not (frozen/'node_modules/@helpers/other').exists()


@pytest.mark.javascript_integration
def test_a_kept_module_gives_way_to_the_dependency_of_t_of_its_name(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.io import read_json
    package = json.dumps({'name': 'NAME', 'version': '1.0.0', 'main': 'lib/main.js'})

    def first(repo):
        # Two dependencies that only t has, and files the test folder keeps under their names. Node would take
        # the kept file where there is one and the dependency otherwise; here the dependency of t is all there
        # is under the name, as it was before modules were kept, and at every commit.
        for path, text in {'widget/package.json': package.replace('NAME', 'widget'), 'widget/lib/main.js': 'module.exports = 42;\n',
                           'gadget/package.json': package.replace('NAME', 'gadget'), 'gadget/lib/main.js': 'module.exports = 43;\n',
                           # A file beside the dependency's, and one in the place of its entry.
                           'test/node_modules/widget/extra.js': 'module.exports = "extra";\n',
                           'test/node_modules/widget/lib/main.js': 'module.exports = 7;\n',
                           # A manifest that names no entry: Node goes on to the dependency for the name.
                           'test/node_modules/gadget/package.json': '{}\n',
                           # Further down, where Node looks first for the test file beside it.
                           'test/deep/node_modules/widget.js': 'module.exports = 8;\n',
                           'test/deep/node_modules/other/index.js': 'module.exports = "other";\n',
                           'test/deep/load.js': 'module.exports = [require("widget"), require("other")];\n'}.items():
            (repo/path).parent.mkdir(parents=True, exist_ok=True)
            (repo/path).write_text(text)
        (repo/'package.json').write_text(json.dumps({**PACKAGE, 'devDependencies': {'widget': 'file:./widget', 'gadget': 'file:./gadget'}}))

    def last(repo):
        # The dependencies go; the source only gets a comment.
        shutil.rmtree(repo/'widget')
        shutil.rmtree(repo/'gadget')
        (repo/'package.json').write_text(json.dumps(PACKAGE))
        (repo/'src/stats.js').write_text('// the same functions\n'+SOURCE_V1)

    dev = '''const assert = require("assert");
describe("names the test folder keeps and t depends on", function () {
  it("are the dependencies of t", function () {
    assert.deepStrictEqual([require("widget"), require("widget/lib/main"), require("gadget")], [42, 42, 43]);
    assert.deepStrictEqual(require("./deep/load.js"), [42, "other"]);
    assert.ok(/\\/widget\\/lib\\/main\\.js$/.test(require.resolve("widget")) && !require.resolve("widget").includes("/test/"));
  });
  it("have no kept file", function () { assert.strictEqual(require("widget/extra"), "extra"); });
});
'''
    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, GENERATED, dev_tests={'names.test.js': dev}, first=first, last=last)
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    record = read_json(exp/'dev/js-tests-t.json')
    assert record['replaced'] == ['deep/node_modules/widget.js', 'node_modules/gadget', 'node_modules/widget']
    assert 'node_modules/widget/extra.js' in record['modules']
    assert 'not placed: deep/node_modules/widget.js, node_modules/gadget, node_modules/widget' in (exp/'state/log.txt').read_text()
    # The same verdicts at t and at the last commit, which no longer has the dependencies.
    for index in (0, 2):
        assert [m['state'] for m in read_json(exp/f'results/raw/{index}-dev.json')['methods']] == ['pass', 'fail']
        placed = exp/f'work/js/checkouts/{index}/test/node_modules'
        assert (placed/'widget').is_symlink() and (placed/'gadget').is_symlink()
        assert sorted(p.name for p in (placed.parent/'deep/node_modules').iterdir()) == ['other']
        assert read_json(exp/f'work/js/checkouts/{index}/.survival-dev-tests.json')['links'] == ['gadget', 'widget']
    assert alive_rows(exp) == [('1', '1'), ('1', '1')]
    # Nothing was removed from the frozen tests or from the dependency of t.
    assert (exp/'dev/js-tests-t/node_modules/widget/extra.js').is_file()
    assert sorted(p.name for p in (exp/'work/js/checkouts/0/node_modules/widget/').iterdir()) == ['lib', 'package.json']


@pytest.mark.javascript_integration
def test_a_kept_module_with_the_name_of_the_package_gives_way_to_the_checkout(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.io import read_json

    def first(repo):
        # The entry of the package is the source file, and the test folder keeps a file of t at the same place
        # under the package's name. A test must load the commit's file by that name, never the kept one.
        (repo/'package.json').write_text(json.dumps({**PACKAGE, 'main': 'src/stats.js'}))
        (repo/'test/node_modules/tiny-stats/src').mkdir(parents=True)
        (repo/'test/node_modules/tiny-stats/src/stats.js').write_text(SOURCE_V1)
        # So does a kept file of that name: Node loads `tiny-stats.js` for the name before it looks at a folder.
        (repo/'test/node_modules/tiny-stats.js').write_text(SOURCE_V1)
        (repo/'test/node_modules/tiny-stats.extra.js').write_text('module.exports = "another name";\n')

    dev = DEV_TEST.replace('it("averages"', 'it("is the checkout\'s", function () {\n'
                           '    assert.ok(!require.resolve("../index.js").includes("/test/"), require.resolve("../index.js"));\n  });\n  it("averages"')
    assert 'is the checkout' in dev
    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, GENERATED, dev_tests={'mean.test.js': dev}, first=first)
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    assert read_json(exp/'dev/js-tests-t.json')['replaced'] == ['node_modules/tiny-stats', 'node_modules/tiny-stats.js']
    assert (exp/'dev/js-tests-t/node_modules/tiny-stats.js').is_file()
    # The change of mean is seen: the test of empty input fails at the last commit and covers the changed line.
    assert alive_rows(exp) == [('3', '1'), ('2', '1')]
    assert [m['state'] for m in read_json(exp/'results/raw/2-dev.json')['methods']] == ['pass', 'pass', 'fail']
    changed = (exp/'results/changed-lines.csv').read_text().splitlines()
    row = dict(zip(changed[0].split(','), changed[-1].split(',')))
    assert (row['all_executable'], row['all_dev_covered'], row['all_dev_covered_passing']) == ('1', '1', '0')
    for index in (0, 2):
        link = exp/f'work/js/checkouts/{index}/test/node_modules/tiny-stats'
        assert link.is_symlink() and link.resolve() == (exp/f'work/js/checkouts/{index}').resolve()
        # A file of another name stays.
        assert sorted(p.name for p in link.parent.iterdir()) == ['tiny-stats', 'tiny-stats.extra.js']


@pytest.mark.javascript_integration
def test_a_node_modules_link_the_test_folder_keeps_is_placed_with_what_it_leads_to(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.io import read_json

    def first(repo):
        # test/node_modules is a link to a folder of modules, and t has a dependency besides.
        for path, text in {'helper/package.json': json.dumps({'name': 'anchor-helper', 'version': '1.0.0', 'main': 'index.js'}),
                           'helper/index.js': 'module.exports = () => 2;\n',
                           'test/fixtures/widget/index.js': 'module.exports = 42;\n',
                           'test/fixtures/@kept/inner/index.js': 'module.exports = 7;\n'}.items():
            (repo/path).parent.mkdir(parents=True, exist_ok=True)
            (repo/path).write_text(text)
        (repo/'test/node_modules').symlink_to('fixtures')
        # Further down, a link to a folder that has a module of the dependency's name: that one is not placed.
        for path, text in {'test/shared/anchor-helper/index.js': 'module.exports = () => 9;\n',
                           'test/shared/near/index.js': 'module.exports = "near";\n',
                           'test/deep/load.js': 'module.exports = [require("anchor-helper")(), require("near")];\n'}.items():
            (repo/path).parent.mkdir(parents=True, exist_ok=True)
            (repo/path).write_text(text)
        (repo/'test/deep/node_modules').symlink_to('../shared')
        (repo/'package.json').write_text(json.dumps({**PACKAGE, 'devDependencies': {'anchor-helper': 'file:./helper'}}))

    dev = '''const assert = require("assert");
const stats = require("../index.js");
describe("mean", function () {
  it("averages", function () { assert.strictEqual(stats.mean([1, 3]), require("anchor-helper")()); });
  it("loads the modules the link leads to", function () {
    assert.deepStrictEqual([require("widget"), require("@kept/inner")], [42, 7]);
    assert.deepStrictEqual(require("./deep/load.js"), [2, "near"]);
    assert.ok(require.resolve("widget").endsWith("/test/fixtures/widget/index.js"));
  });
});
'''
    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, GENERATED, dev_tests={'mean.test.js': dev}, first=first)
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    record = read_json(exp/'dev/js-tests-t.json')
    assert (record['modules'], record['replaced']) == (['deep/node_modules', 'node_modules'], ['deep/node_modules/anchor-helper'])
    assert os.readlink(exp/'dev/js-tests-t/node_modules') == 'fixtures'
    assert alive_rows(exp) == [('2', '1'), ('2', '1')]
    # Placed, the link is a folder: the modules it led to and the dependency of t side by side,
    # and nothing was added to the folder it led to.
    for index in (0, 2):
        test = exp/f'work/js/checkouts/{index}/test'
        assert not (test/'node_modules').is_symlink()
        assert sorted(p.name for p in (test/'node_modules').iterdir()) == ['@kept', 'anchor-helper', 'tiny-stats', 'widget']
        assert sorted(p.name for p in (test/'fixtures').iterdir()) == ['@kept', 'widget']
        assert not (test/'deep/node_modules').is_symlink() and [p.name for p in (test/'deep/node_modules').iterdir()] == ['near']
        assert sorted(p.name for p in (test/'shared').iterdir()) == ['anchor-helper', 'near']
        assert read_json(exp/f'work/js/checkouts/{index}/.survival-dev-tests.json')['links'] == ['anchor-helper']


def test_kept_modules_of_a_package_below_the_repository_root(tmp_path):
    from test_survival.js.adapter import JavaScriptAdapter
    repo = tmp_path/'repo'
    files = {'pkg/test/a.test.js': '', 'pkg/test/node_modules/own/index.js': 'module.exports = 1;\n',
             'pkg/test/deep/node_modules/@scope/inner/run.js': '#!/usr/bin/env node\n', 'test/node_modules/outside/index.js': ''}
    for path, text in files.items():
        (repo/path).parent.mkdir(parents=True, exist_ok=True)
        (repo/path).write_text(text)
    (repo/'pkg/test/deep/node_modules/@scope/inner/run.js').chmod(0o755)
    (repo/'pkg/test/node_modules/own/link.js').symlink_to('index.js')
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
    subprocess.run(['git', '-C', str(repo), 'add', '-A'], check=True)
    subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 't'], check=True)
    adapter = JavaScriptAdapter(tmp_path/'exp', {'project': {'repo': str(repo), 'module': 'pkg'}, 'javascript': {}})
    target = tmp_path/'frozen'
    kept = ['deep/node_modules/@scope/inner/run.js', 'node_modules/own/index.js', 'node_modules/own/link.js']
    assert adapter.copy_kept_modules('HEAD', 'test', target) == kept
    assert (target/'node_modules/own/index.js').read_text() == 'module.exports = 1;\n'
    assert os.readlink(target/'node_modules/own/link.js') == 'index.js'
    assert os.access(target/'deep/node_modules/@scope/inner/run.js', os.X_OK) and not (target/'a.test.js').exists()
    # A folder the commit does not have (a build makes it) keeps nothing.
    assert adapter.copy_kept_modules('HEAD', 'built', tmp_path/'none') == [] and not (tmp_path/'none').exists()
    # What the commit tracks is kept, also where an archive of the commit leaves it out.
    (repo/'.gitattributes').write_text('pkg/test/node_modules export-ignore\n')
    subprocess.run(['git', '-C', str(repo), 'add', '-A'], check=True)
    subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 'ignored'], check=True)
    assert adapter.copy_kept_modules('HEAD', 'test', tmp_path/'again') == kept
    assert (tmp_path/'again/node_modules/own/index.js').read_text() == 'module.exports = 1;\n'


# Lines that run outside every test --------------------------------------------
OUTSIDE_MODULE = """const table = {};
table.a = 1;
exports.f = function () {
  return table.a;
};
exports.setup = function () {
  return 2;
};
exports.teardown = function () {
  return 3;
};
exports.unused = function () {
  return 4;
};
"""
OUTSIDE_MOCHA = """const m = require('../src/m.js');
describe('A', () => {
  before(() => { m.setup(); });
  afterEach(() => { m.teardown(); });
  it('calls f', () => { m.f(); });
  it('calls nothing', () => {});
  it.skip('is skipped', () => { m.unused(); });
  it('skips itself', function () { m.unused(); this.skip(); });
});
"""
# The top-level statements of the module, the "before all" hook (7) and the "after each" hook (10). What a test that
# skips itself ran (13) is neither a reported test's nor outside one.
OUTSIDE_LINES = [['src/m.js', n] for n in (1, 2, 3, 6, 7, 9, 10, 12)]


def outside_package(tmp_path, tests):
    from test_survival.js.adapter import JavaScriptAdapter
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    adapter = JavaScriptAdapter(tmp_path/'exp', config)
    base = adapter.root(1)
    (base/'src').mkdir(parents=True)
    (base/'src/m.js').write_text(OUTSIDE_MODULE)
    (base/'t').mkdir()
    for name, text in tests.items():
        (base/'t'/name).write_text(text)
    return adapter, base


@pytest.mark.javascript_integration
def test_lines_that_run_outside_every_mocha_test_are_kept_for_the_process(tmp_path):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    failing = "const m = require('../src/m.js');\nit('fails', () => { throw new Error('no'); });\n"
    broken = "const m = require('../src/m.js');\nrequire('./missing');\nit('never', () => {});\n"
    adapter, base = outside_package(tmp_path, {'a.test.js': OUTSIDE_MOCHA, 'b.test.js': failing, 'c.test.js': broken})
    files = [base/'t'/name for name in ('a.test.js', 'b.test.js', 'c.test.js')]
    run = adapter.run_tests(1, 'together', 'mocha', base, files, ['src/m.js'], coverage=True)
    # A test's own lines are what ran from its start to its end, as before.
    assert {i: u['lines'] for i, u in run['units'].items()} == {
        't/a.test.js::A > calls f': [['src/m.js', 4]], 't/a.test.js::A > calls nothing': [], 't/b.test.js::fails': []}
    # One process ran the three files: the lines no test owns are its lines, once.
    assert list(run['outside'].values()) == [dict(files=['t/a.test.js', 't/b.test.js', 't/c.test.js'], lines=OUTSIDE_LINES)]

    # Each file in a process of its own, as generated files run: every process loads the module.
    run = adapter.run_tests(1, 'alone', 'mocha', base, files, ['src/m.js'], coverage=True, alone=True)
    loaded = [['src/m.js', n] for n in (1, 2, 3, 6, 9, 12)]
    assert sorted(run['outside'].values(), key=lambda e: e['files']) == [
        dict(files=['t/a.test.js'], lines=OUTSIDE_LINES),
        # The same lines in two processes are kept once, with the files of both.
        dict(files=['t/b.test.js', 't/c.test.js'], lines=loaded)]
    assert list(run['load_errors']) == ['t/c.test.js']
    # Without coverage nothing is recorded.
    assert adapter.run_tests(1, 'plain', 'mocha', base, files, ['src/m.js'], coverage=False)['outside'] == {}


@pytest.mark.javascript_integration
def test_lines_that_run_outside_every_tap_test_are_kept_for_the_process(tmp_path):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    text = ("const t = require('tap');\nconst m = require('../src/m.js');\n"
            "t.test('outer', (t) => {\n  m.setup();\n  t.test('calls f', (t) => { m.f(); t.end(); });\n  m.teardown();\n  t.end();\n});\n")
    adapter, base = outside_package(tmp_path, {'a.test.js': text})
    (base/'package.json').write_text(json.dumps(dict(name='tap-outside', version='1.0.0', devDependencies={'tap': '16.3.10'})))
    subprocess.run(['npm', 'install', '--no-audit', '--no-fund', '--ignore-scripts'], cwd=base, check=True, timeout=300,
                   capture_output=True)
    run = adapter.run_tests(1, 'tap', 'tap', base, [base/'t/a.test.js'], ['src/m.js'], coverage=True)
    assert {i: (u['state'], u['lines']) for i, u in run['units'].items()} == {'t/a.test.js::outer > calls f': ('pass', [['src/m.js', 4]])}
    # The body of the outer test around its subtest belongs to no reported test.
    assert list(run['outside'].values()) == [dict(files=['t/a.test.js'], lines=OUTSIDE_LINES)]


def test_cover_counts_outside_lines_for_the_tests_of_their_process(tmp_path, monkeypatch):
    from test_survival.io import read_csv, write_json
    from test_survival.js.stages import cover
    exp = tmp_path
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))

    class Adapter:
        def universe(self, index, files):
            return dict(files={'src/m.js': dict(lines=[1, 2, 3, 4, 5])}, errors={})

    ids = ['pass.js::p', 'fail.js::f', 'broken.js::b', 'late.js::t', 'hook.js::h', 'empty.js::e ${n}']
    frozen = {'g': [dict(id=i, file=i.split('::')[0]) for i in ids]}
    write_json(exp/'results/raw/0-g.json', dict(methods=[
        dict(id='pass.js::p', state='pass', lines=[['src/m.js', 1]], ran=True),
        dict(id='fail.js::f', state='fail', lines=[], ran=True),
        dict(id='broken.js::b', state='compile-fail'),
        dict(id='late.js::t', state='timeout'),
        # Counted as failed without running: a "before" hook failed, a loop declared no test.
        dict(id='hook.js::h', state='fail', lines=[]),
        dict(id='empty.js::e ${n}', state='fail', lines=[], instances=0)],
        outside=[dict(files=['pass.js'], lines=[['src/m.js', 2], ['other.js', 9]]),
                 dict(files=['fail.js'], lines=[['src/m.js', 3]]),
                 # No test of these files ran to its end, so what their processes executed is not the group's.
                 dict(files=['broken.js'], lines=[['src/m.js', 4]]),
                 dict(files=['hook.js', 'empty.js'], lines=[['src/m.js', 5]])]), compress=True)
    cover.line_maps(exp, config, Adapter(), 0, ['src/m.js'], ['g'], frozen)
    rows = {int(r['line']): (r['covered'], r['covered_passing']) for r in read_csv(exp/'results/coverage/0-g-lines.csv')}
    assert rows == {1: ('yes', 'yes'), 2: ('yes', 'yes'), 3: ('yes', 'no'), 4: ('no', 'no'), 5: ('no', 'no')}
    # A row saved before these lines were recorded has none.
    write_json(exp/'results/raw/0-g.json', dict(methods=[dict(id='pass.js::p', state='pass', lines=[['src/m.js', 1]], ran=True)]), compress=True)
    cover.line_maps(exp, config, Adapter(), 0, ['src/m.js'], ['g'], dict(g=frozen['g'][:1]))
    assert [r['covered'] for r in read_csv(exp/'results/coverage/0-g-lines.csv')] == ['yes', 'no', 'no', 'no', 'no']


def test_cover_counts_no_line_of_a_test_that_does_not_pass_at_t(tmp_path):
    """A group from t on is its tests passing at t. A test that is not one of them
    brings neither its own lines nor the lines its process ran outside every test."""
    from test_survival.io import read_csv, write_json
    from test_survival.js.stages import cover
    from test_survival.rules.coverage import outside_lines
    exp = tmp_path
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))

    class Adapter:
        def universe(self, index, files):
            return dict(files={'src/m.js': dict(lines=[1, 2, 3, 4])}, errors={})

    followed = {'g': [dict(id='kept.js::k', file='kept.js')]}
    raw = dict(methods=[
        dict(id='kept.js::k', state='fail', lines=[['src/m.js', 1]], ran=True),
        # Failed at t and passes here: still not a test of the group.
        dict(id='late.js::l', state='pass', lines=[['src/m.js', 2]], ran=True),
        dict(id='kept.js::other', state='pass', lines=[['src/m.js', 4]], ran=True)],
        outside=[dict(files=['kept.js'], lines=[['src/m.js', 3]]),
                 dict(files=['late.js'], lines=[['src/m.js', 2]])])
    write_json(exp/'results/raw/5-g.json', raw, compress=True)
    cover.line_maps(exp, config, Adapter(), 5, ['src/m.js'], ['g'], followed)
    rows = {int(r['line']): (r['covered'], r['covered_passing']) for r in read_csv(exp/'results/coverage/5-g-lines.csv')}
    # kept.js::other passed in the process of kept.js, but only the followed test decides for that process.
    assert rows == {1: ('yes', 'no'), 2: ('no', 'no'), 3: ('yes', 'no'), 4: ('no', 'no')}
    assert outside_lines(raw, followed['g']) == ({('src/m.js', 3)}, set())
    assert outside_lines(raw, []) == (set(), set())


@pytest.mark.javascript_integration
def test_an_experiment_measured_before_outside_lines_were_kept_is_measured_again(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.config import OUTSIDE_RULE, STAGES, canonical_hash, stage_hash, stage_inputs
    from test_survival.io import read_json, write_json
    from test_survival.js import common
    project = {'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}

    def stages(config):
        return {stage for stage in STAGES if stage_inputs(config, stage).get('outside_rule') == OUTSIDE_RULE}

    # Part of survive and the stages after it for every JavaScript experiment: developer tests lose these lines too.
    assert stages(validate(javascript(project=project))) == {'survive', 'cover', 'report'}
    assert stages(validate(javascript(project=project, javascript={'dev_runner': 'mocha'},
                                      generators=[{'name': 'o', 'method': 'ouedraogo', 'impl': 'native'}]))) == {'survive', 'cover', 'report'}
    assert stages(validate({'name': 'j', 'anchor': 't', 'project': {'repo': str(tmp_path)}})) == set()

    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, GENERATED)
    # An experiment measured while these lines were dropped.
    monkeypatch.setattr(common, 'OUTSIDE_RULE', 'dropped')
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    for stage in ('survive', 'cover', 'report'):
        before = canonical_hash({k: v for k, v in stage_inputs(config, stage).items() if k != 'outside_rule'})
        assert before != stage_hash(config, stage)
        write_json(exp/'state'/f'{stage}.json', dict(read_json(exp/'state'/f'{stage}.json'), config_hash=before))
    monkeypatch.setattr(common, 'OUTSIDE_RULE', OUTSIDE_RULE)

    def measured():
        return {f.name: f.stat().st_mtime_ns for f in (exp/'results/raw').glob('*.json*')
                if read_json(f.with_name(f.name.removesuffix('.gz')))['status'] == 'evaluated'}

    rows = measured()
    responses = {str(f.relative_to(exp)): f.stat().st_mtime_ns for f in (exp/'generated').rglob('response.md')}
    assert len(rows) == 4
    # Every group is measured again from survive; no model call is made.
    assert pipeline.run(exp, config, no_panel=True, no_progress=True) == ['survive', 'cover', 'report']
    again = measured()
    assert set(again) == set(rows) and all(again[name] != rows[name] for name in rows)
    assert responses == {str(f.relative_to(exp)): f.stat().st_mtime_ns for f in (exp/'generated').rglob('response.md')}



def test_survive_test_timeout_is_part_of_survive_and_later_only(tmp_path):
    from test_survival.config import STAGES, as_written, stage_hash
    project = {'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}
    generators = [{'name': 'o', 'method': 'ouedraogo', 'impl': 'native'}]

    def hashes(**survival):
        config = validate(javascript(project=project, generators=generators, survival={'execution': 'batch', **survival}))
        return config, {**{s: stage_hash(config, s) for s in STAGES}, 'generate/o': stage_hash(config, 'generate', 'o')}

    plain, before = hashes()
    assert plain['survival']['test_timeout'] is None
    shorter, after = hashes(test_timeout=30)
    assert shorter['survival']['test_timeout'] == 30
    # What was prepared, scoped and generated under runner.timeouts.test_class stays current.
    assert {name for name in before if before[name] != after[name]} == {'survive', 'cover', 'report'}
    assert hashes(test_timeout=20)[1]['survive'] != after['survive']
    # Written with the usual limit it is still a statement about survive.
    assert hashes(test_timeout=120)[1]['generate'] == before['generate']
    for value in (0, -1, '30', 1.5, True):
        with pytest.raises(ConfigError, match='survival.test_timeout'):
            hashes(test_timeout=value)
    # A key written without a value is the key left out, also for the hashes, as YAML gives it and as a
    # configuration written out with its defaults has it.
    for text in ('test_timeout:', 'test_timeout: null', 'test_timeout: ~'):
        written = yaml.safe_load('{execution: batch, '+text+' }')
        assert written == {'execution': 'batch', 'test_timeout': None}
        blank, same = hashes(**written)
        assert blank['survival']['test_timeout'] is None and same == before
        assert 'test_timeout' not in as_written(blank)['survival']
    # Java cannot use it: a value is refused, and a blank key changes no hash there either.
    java = {'name': 'j', 'anchor': 't', 'project': {'repo': str(tmp_path)}}
    usual = {s: stage_hash(validate(java), s) for s in STAGES}
    for execution in ('legacy', 'batch'):
        with pytest.raises(ConfigError, match='survival.test_timeout is implemented for JavaScript only'):
            validate({**java, 'survival': {'execution': execution, 'test_timeout': 30}})
    for survival in ({'test_timeout': None}, yaml.safe_load('{test_timeout: }')):
        blank = validate({**java, 'survival': survival})
        assert blank['survival']['test_timeout'] is None and 'survival' not in as_written(blank)
        assert {s: stage_hash(blank, s) for s in STAGES} == usual


def test_a_test_timeout_limits_one_test_and_not_the_whole_run(tmp_path, monkeypatch):
    from test_survival.io import read_json
    from test_survival.js.adapter import STALL_GRACE, JavaScriptAdapter
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'},
                                 runner={'timeouts': {'build': 600, 'compile': 300, 'test_class': 120}}))
    adapter = JavaScriptAdapter(tmp_path/'exp', config)
    base = adapter.root(1)
    base.mkdir(parents=True)
    files = [base/'a.test.js', base/'b.test.js']
    calls = []

    def execute(command, cwd, log, timeout, env=None, stall=None):
        calls.append(dict(test_ms=read_json(Path(command[-1]))['timeout_ms'], run=timeout, quiet=stall[1]))
        Path(read_json(Path(command[-1]))['out']).write_text(json.dumps({'event': 'done'})+'\n')
        return dict(exit_code=0)

    monkeypatch.setattr(adapter, 'runtime', lambda: tmp_path/'runtime')
    monkeypatch.setattr(adapter, 'execute', execute)
    adapter.run_tests(1, 'usual', 'mocha', base, files, [], coverage=False, restore=False)
    adapter.run_tests(1, 'shorter', 'mocha', base, files, [], coverage=False, restore=False, test_timeout=30)
    adapter.run_tests(1, 'alone', 'mocha', base, files, [], coverage=False, restore=False, alone=True, test_timeout=30)
    adapter.run_tests(1, 'longer', 'mocha', base, files, [], coverage=False, restore=False, test_timeout=200)
    usual, shorter, first, second, longer = calls
    assert usual == dict(test_ms=120000, run=120*2+60, quiet=120+STALL_GRACE)
    # One test may take 30 seconds, and a run that starts nothing for that long (and the grace) is stopped.
    # The whole run keeps its limit: a file of many tests that each finish in time is not cut short.
    assert shorter == dict(test_ms=30000, run=120*2+60, quiet=30+STALL_GRACE)
    assert first == second == dict(test_ms=30000, run=120+60, quiet=30+STALL_GRACE)
    assert longer == dict(test_ms=200000, run=200*2+60, quiet=200+STALL_GRACE)
    # The whole run is never given more than four times the build limit, as before.
    calls.clear()
    adapter.run_tests(1, 'many', 'mocha', base, [base/f'{n}.test.js' for n in range(40)], [], coverage=False, restore=False, test_timeout=30)
    assert calls == [dict(test_ms=30000, run=600*4, quiet=30+STALL_GRACE)]


OWN_LIMITS = """describe('limits', function () {
  const later = (done) => setTimeout(done, 1350);
  it('default', function (done) { later(done); });
  it('own limit', function (done) { this.timeout(5000); later(done); });
  it('no limit', function (done) { this.timeout(0); later(done); });
});
describe('slow hook', function () {
  before(function (done) { setTimeout(done, 1350); });
  it('instant', function () {});
});
describe('slow hook with its own limit', function () {
  before(function (done) { this.timeout(5000); setTimeout(done, 1350); });
  it('instant', function () {});
});
"""


@pytest.mark.javascript_integration
def test_a_test_timeout_is_the_default_of_tests_and_hooks_that_set_none(tmp_path):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.js.adapter import JavaScriptAdapter
    config = validate(javascript(project={'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}))
    adapter = JavaScriptAdapter(tmp_path/'exp', config)
    base = adapter.root(1)
    base.mkdir(parents=True)
    (base/'own.test.js').write_text(OWN_LIMITS)
    titles = ['limits > default', 'limits > own limit', 'limits > no limit', 'slow hook > instant', 'slow hook with its own limit > instant']
    rows = [dict(id=f'own.test.js::{title}', file='own.test.js') for title in titles]

    def states(**limit):
        run = adapter.run_tests(1, 'own', 'mocha', base, [base/'own.test.js'], [], coverage=False, restore=False, **limit)
        assert not run['timeouts'] and not run['crashes']
        return [(m['state'], 'Timeout of 1000ms exceeded' in m.get('message', '')) for m in classify(rows, run)]

    assert states() == [('pass', False)]*5
    # As with runner.timeouts.test_class, the limit is the one Mocha gives a test or a hook that sets none:
    # a test with a limit of its own keeps it, and a hook that runs into the default fails the tests behind it.
    assert states(test_timeout=1) == [('fail', True), ('pass', False), ('pass', False), ('fail', True), ('pass', False)]


SLOW_GENERATED = """const assert = require('assert');
const tiny_stats = require('tiny-stats');
describe('sum', function () {
  it('adds', function () { assert.strictEqual(tiny_stats.sum([1, 2]), 3); });
  it('adds later', function (done) { setTimeout(function () { assert.strictEqual(tiny_stats.sum([1, 2]), 3); done(); }, 2500); });
});
"""


@pytest.mark.javascript_integration
def test_survive_measures_under_its_own_test_timeout_without_generating_again(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival import config as cfg
    from test_survival.io import read_csv, read_json
    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, SLOW_GENERATED)
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'

    def states():
        return {(f.name.split('-')[0], m['id'].split(' > ')[-1]): m['state']
                for f in (exp/'results/raw').glob('*-ouedraogo.json*')
                for raw in [read_json(f.with_name(f.name.removesuffix('.gz')))] if raw['status'] == 'evaluated'
                for m in raw['methods']}

    def kept():
        return {str(f.relative_to(exp)): f.stat().st_mtime_ns
                for folder in ('generated', 'population') for f in (exp/folder).rglob('*') if f.is_file()}

    assert states() == {('0', 'adds'): 'pass', ('0', 'adds later'): 'pass', ('2', 'adds'): 'pass', ('2', 'adds later'): 'pass'}
    before = kept()
    developer = read_json(exp/'results/raw/2-dev.json')['key']
    data = json.loads((exp/'experiment.yaml').read_text())
    data['survival']['test_timeout'] = 1
    (exp/'experiment.yaml').write_text(json.dumps(data))
    config = cfg.load(exp)
    # The stages before survive are current, so survive can be asked for alone.
    assert pipeline.run(exp, config, stage='survive', no_panel=True, no_progress=True) == ['survive']
    assert states() == {('0', 'adds'): 'pass', ('0', 'adds later'): 'fail', ('2', 'adds'): 'pass', ('2', 'adds later'): 'fail'}
    message = next(m['message'] for m in read_json(exp/'results/raw/2-ouedraogo.json')['methods'] if m['state'] == 'fail')
    assert 'Timeout of 1000ms exceeded' in message
    # Every group was measured again, the developer tests too, and nothing was generated or counted again.
    assert read_json(exp/'results/raw/2-dev.json')['key'] != developer
    assert pipeline.run(exp, config, no_panel=True, no_progress=True) == ['cover', 'report']
    assert kept() == before
    curve = read_csv(exp/'results/survival.csv')
    assert [r['ouedraogo_alive'] for r in curve if r['evaluated'] == 'yes'] == ['1', '1']


# A test's own run is never outside a test, also when the test does not reach its end.
OUTSIDE_UNFINISHED = """const m = require('../src/m.js');
describe('retried', function () {
  this.retries(1);
  let attempt = 0;
  afterEach(() => { m.teardown(); });
  it('passes', () => {});
  it('fails twice', () => { if (attempt++ === 0) m.f(); throw new Error('no'); });
});
describe('setup', () => {
  describe('throws', () => {
    beforeEach(() => { m.unused(); throw new Error('setup'); });
    it('never runs', () => {});
  });
});
"""


@pytest.mark.javascript_integration
def test_a_test_that_does_not_reach_its_end_leaves_nothing_outside(tmp_path):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival.js.stages.population import units
    never = "const m = require('../src/m.js');\ndescribe('B', () => {\n  before(() => { throw new Error('setup'); });\n  it('never', () => {});\n});\n"
    empty = "const m = require('../src/m.js');\ndescribe('C', () => {\n  for (const n of []) { it(`never ${n}`, () => {}); }\n});\n"
    # A process that exits early, after a test that failed (d), after one that passed (e), before any test ended (f).
    crash = "const m = require('../src/m.js');\nit('ended', () => { m.setup();%s });\nit('exits', () => { m.f(); process.exit(1); });\n"
    crashes = {'d.test.js': crash % " throw new Error('no');", 'e.test.js': crash % '',
               'f.test.js': "const m = require('../src/m.js');\nit('exits', () => { m.f(); process.exit(1); });\nit('never', () => {});\n"}
    texts = {'a.test.js': OUTSIDE_UNFINISHED, 'b.test.js': never, 'c.test.js': empty}
    adapter, base = outside_package(tmp_path, {**texts, **crashes})
    files = [base/'t'/name for name in texts]
    run = adapter.run_tests(1, 'alone', 'mocha', base, files, ['src/m.js'], coverage=True, alone=True)
    assert {i: (u['state'], u['ran'], u['lines']) for i, u in run['units'].items()} == {
        't/a.test.js::retried > passes': ('pass', True, []),
        # Mocha reports the last attempt, which did not call f.
        't/a.test.js::retried > fails twice': ('fail', True, []),
        't/a.test.js::setup > throws > never runs': ('fail', False, []),
        't/b.test.js::B > never': ('fail', False, [])}
    loaded = [['src/m.js', n] for n in (1, 2, 3, 6, 9, 12)]
    # What the first attempt (4) and the failing "before each" hook (13) ran is left out; the
    # "after each" hook after each attempt (10) is outside a test.
    assert sorted(run['outside'].values(), key=lambda e: e['files']) == [
        dict(files=['t/a.test.js'], lines=sorted(loaded+[['src/m.js', 10]])),
        dict(files=['t/b.test.js', 't/c.test.js'], lines=loaded)]
    expected = [row for name, text in texts.items() for row in units('t/'+name, text)]
    methods = {m['id']: m for m in classify(expected, run)}
    # Counted as failed, and did not run: a failing hook, a loop that declared no test.
    assert {i: (m['state'], m.get('ran')) for i, m in methods.items()} == {
        't/a.test.js::retried > passes': ('pass', True), 't/a.test.js::retried > fails twice': ('fail', True),
        't/a.test.js::setup > throws > never runs': ('fail', None), 't/b.test.js::B > never': ('fail', None),
        't/c.test.js::C > never ${n}': ('fail', None)}
    from test_survival.rules.coverage import outside_lines
    covered, passing = outside_lines(dict(methods=list(methods.values()), outside=list(run['outside'].values())), expected)
    # Only the process of a.test.js ran a test to its end; the files that loaded the module and ran none add nothing.
    assert sorted(covered) == sorted(passing) == [('src/m.js', n) for n in (1, 2, 3, 6, 9, 10, 12)]

    # A crash is another case: the process ended while a test ran. A test that ended before it ran to its end
    # whatever its verdict: the failed one is reported, the passed one gets no verdict (teardown that never ran
    # could undo the pass) and no lines, and both are known to have run.
    run = adapter.run_tests(1, 'crash', 'mocha', base, [base/'t'/name for name in crashes], ['src/m.js'], coverage=True, alone=True)
    assert sorted(run['crashes']) == ['t/d.test.js', 't/e.test.js', 't/f.test.js'] and not run['timeouts']
    assert {i: u['state'] for i, u in run['units'].items()} == {'t/d.test.js::ended': 'fail'}
    assert {i: sorted(u) for i, u in run['ended'].items()} == {'t/e.test.js::ended': ['column', 'event', 'file', 'id', 'line', 'title', 'titles']}
    expected = [row for name, text in crashes.items() for row in units('t/'+name, text)]
    methods = {m['id']: m for m in classify(expected, run)}
    assert {i: (m['state'], m.get('ran'), m.get('lines')) for i, m in methods.items()} == {
        't/d.test.js::ended': ('fail', True, [['src/m.js', 7]]), 't/d.test.js::exits': ('error', None, None),
        't/e.test.js::ended': ('error', True, None), 't/e.test.js::exits': ('error', None, None),
        't/f.test.js::exits': ('error', None, None), 't/f.test.js::never': ('error', None, None)}
    # What the test that was cut short ran (4) is not outside a test.
    assert list(run['outside'].values()) == [dict(files=['t/d.test.js', 't/e.test.js', 't/f.test.js'], lines=loaded)]

    def counted(*files):
        rows = [row for row in expected if row['file'] in files]
        raw = dict(methods=[methods[row['id']] for row in rows], outside=list(run['outside'].values()))
        covered, passing = outside_lines(raw, rows)
        return len(covered), len(passing)

    # The lines of the process count the same after the pass as after the failure, and never as covered by passing
    # tests; a process that exited before any test ended adds nothing.
    assert counted('t/d.test.js') == counted('t/e.test.js') == (len(loaded), 0)
    assert counted('t/f.test.js') == (0, 0)


@pytest.mark.javascript_integration
def test_a_changed_line_that_only_runs_while_the_package_loads_reaches_the_report(tmp_path, monkeypatch):
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')

    def last(repo):
        (repo/'src/stats.js').write_text(SOURCE_V1.replace('module.exports = { mean, sum };', 'module.exports = { sum, mean };'))

    exp, config, repo, pipeline = tiny_experiment(tmp_path, monkeypatch, GENERATED, last=last)
    assert pipeline.run(exp, config, no_panel=True, no_progress=True)[-1] == 'report'
    with (exp/'results/changed-lines.csv').open() as stream:
        row = list(csv.DictReader(stream))[-1]
    # Both groups load the package, so both cover the changed line, with passing tests.
    assert [row[key] for key in ('all_executable', 'all_dev_covered', 'all_dev_covered_passing', 'all_ouedraogo_covered',
                                 'all_ouedraogo_covered_passing')] == ['1', '1', '1', '1', '1']
    # No test owns it: the per-test files hold the tests' own lines.
    with (exp/'results/per-test-changed-lines-commits.csv').open() as stream:
        commits = list(csv.DictReader(stream))
    assert [(r['group'], r['executable'], r['union_covered'], r['touching']) for r in commits] == [
        ('dev', '1', '0', '0'), ('ouedraogo', '1', '0', '0')]
    assert '0 / 1' in (exp/'results/table6-per-test-changed-line-coverage.md').read_text()


@pytest.mark.javascript_integration
def test_a_ktester_round_of_another_repair_rule_is_generated_again_and_not_kept(tmp_path, monkeypatch):
    # An experiment generated and measured by the version that repaired a file until every test of it passed, then run
    # by this one. Each of its two files had nine of ten tests passing, was repaired once and kept with ten. This
    # version keeps the first: it takes nothing of that round, asks nothing beside it, and after the group is generated
    # again the experiment is the one a clean run of this version makes.
    pytest.importorskip('tree_sitter_javascript')
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival import config as cfg, pipeline
    from test_survival.io import read_json, write_json
    from test_survival.js.generators import ktester
    from test_survival.model import openrouter
    repo = tmp_path/'repo'
    (repo/'src').mkdir(parents=True)
    (repo/'test').mkdir()
    (repo/'package.json').write_text(json.dumps(PACKAGE))
    (repo/'src/stats.js').write_text(SOURCE_V1)
    (repo/'index.js').write_text('module.exports = require("./src/stats.js");\n')
    (repo/'test/mean.test.js').write_text(DEV_TEST)
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)

    def commit(message):
        subprocess.run(['git', '-C', str(repo), 'add', '-A'], check=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', message], check=True)

    commit('t')
    subprocess.run(['git', '-C', str(repo), 'tag', 'v1'], check=True)
    (repo/'src/stats.js').write_text(SOURCE_V2)
    commit('empty input returns 0')
    monkeypatch.setenv('OPENROUTER_API_KEY', 'no-call-is-made-0f3a')
    sent = []

    def tests(count, failing=()):
        return ''.join(f"  it('{name} {i}', function () {{ assert.strictEqual({2 if i in failing else 1}, 1); }});\n"
                       for name, i in ((name, i) for name, i in count))

    def fake_send(self, directory, body, prompt, key):
        sent.append((directory.parent.name, directory.name))
        head = "```javascript\nconst assert = require('assert');\ndescribe('told', function () {\n"
        if directory.name.startswith('cases-'):
            text = '```json\n[{"group": "plain", "cases": [{"input": [[1, 3]], "expected": "a number"}]}]\n```'
        elif directory.name == 'init':
            text = head+tests([('framework', 0)])+'});\n```'
        elif directory.name == 'gencode':
            # Nine tests, the last of which fails at t and at every commit.
            text = head+tests([('case', i) for i in range(9)], failing={8})+'});\n```'
        else:
            text = head+tests([('repaired', i) for i in range(10)])+'});\n```'
        (directory/'response.md').write_text(text)
        return dict(status='ok', http_status=200), text

    monkeypatch.setattr(openrouter.OpenRouter, '_send', fake_send)

    def experiment(folder):
        folder.mkdir(exist_ok=True)
        (folder/'experiment.yaml').write_text(json.dumps({
            'name': 'upgrade', 'project': {'repo': str(repo), 'language': 'javascript', 'build': 'npm'}, 'anchor': 'v1',
            'range': {'branch': 'main'}, 'javascript': {'dev_runner': 'mocha', 'import_rewrite': {'../index.js': 'tiny-stats'}},
            'scope': {'rule': 'explicit', 'classes': ['src/stats.js']}, 'survival': {'execution': 'batch'},
            'coverage': {'universe': 'production'},
            'generators': [{'name': 'ktester', 'method': 'ktester', 'impl': 'native', 'params': {'fix_tries': 2, 'workers': 1}}]}))
        return folder

    def measured(folder):
        """What the experiment kept and measured: every test file with its text, the repairs, and the survival table."""
        directory = folder/'generated/ktester/round1'
        records = read_json(directory/'generation.json')
        return (sorted((Path(record['file']).name, (folder/record['file']).read_text()) for record in records),
                sorted((record['function'], json.dumps(record['repair'])) for record in records),
                (folder/'results/survival.csv').read_text())

    def saved(folder):
        directory = folder/'generated/ktester/round1'
        return {path.relative_to(directory).as_posix(): path.read_text()
                for part in ('runs', 'records', 'sources') for path in sorted((directory/part).rglob('*')) if path.is_file()}

    exp = experiment(tmp_path/'exp')
    directory = exp/'generated/ktester/round1'
    with monkeypatch.context() as before:
        # The version before: a file passed when every test of it did, and neither the round nor the stages said a repair rule.
        before.setattr(ktester, 'PASS_RATE', 1.0)
        before.setattr(cfg, 'KTESTER_REPAIR_RULE', 'until-every-test-passed')
        before.setattr(ktester, 'KTESTER_REPAIR_RULE', 'until-every-test-passed')
        pipeline.run(exp, cfg.load(exp), no_panel=True, no_progress=True)
        said = read_json(directory/'targets.json')
        write_json(directory/'targets.json', {key: value for key, value in said.items() if key != 'repair'})
    old = measured(exp)
    every = [dict(flag='run-error', passrate=0.9), dict(flag='pass', passrate=1.0), dict(chosen=1, flag='pass', passrate=1.0)]
    assert [json.loads(repair) for _, repair in old[1]] == [every, every] and len(sent) == 12
    assert all('repaired 9' in text and 'case 8' not in text for _, text in old[0])
    was = saved(exp)
    sent.clear()
    # This version stops at the round, before a model call, and names the rerun of the group. Nothing of the round is changed.
    for _ in range(2):
        with pytest.raises(RuntimeError, match=r'generated/ktester/round1/generation.json repaired its files by another rule.*'
                                                 r'--group ktester --force'):
            pipeline.run(exp, cfg.load(exp), no_panel=True, no_progress=True)
        assert sent == [] and saved(exp) == was and measured(exp) == old
    # So it does at a round of that version that had not ended: with the records of some targets and the calls of another.
    ended, record = (directory/'generation.json').read_text(), sorted((directory/'records').iterdir())[-1]
    held = record.read_text()
    (directory/'generation.json').unlink()
    record.unlink()
    with pytest.raises(RuntimeError, match=r'generated/ktester/round1 repaired its files by another rule.*--group ktester --force'):
        pipeline.run(exp, cfg.load(exp), no_panel=True, no_progress=True)
    (directory/'generation.json').write_text(ended)
    record.write_text(held)
    assert sent == [] and saved(exp) == was
    # The group generated again, and the stages after it: nine of ten is a file that passed, kept with its failing test.
    assert pipeline.run(exp, cfg.load(exp), stage='generate', group='ktester', force=True, no_panel=True, no_progress=True)[-1] == 'generate'
    pipeline.run(exp, cfg.load(exp), no_panel=True, no_progress=True)
    now = measured(exp)
    first = [dict(flag='pass', passrate=0.9), dict(chosen=0, flag='pass', passrate=0.9)]
    assert [json.loads(repair) for _, repair in now[1]] == [first, first] and len(sent) == 10 and not [call for call in sent if 'repair' in call[1]]
    assert all('case 8' in text and 'repaired' not in text for _, text in now[0])
    assert read_json(directory/'targets.json')['repair'] == ktester.KTESTER_REPAIR_RULE
    # It is the experiment of a clean run of this version, and not the one measured before: a test of each file fails at t.
    clean = experiment(tmp_path/'clean')
    pipeline.run(clean, cfg.load(clean), no_panel=True, no_progress=True)
    assert measured(clean) == now and now[2] != old[2]
    # A run of this version goes on with its own round and keeps its records as they are.
    sent.clear()
    was = saved(exp)
    pipeline.run(exp, cfg.load(exp), no_panel=True, no_progress=True)
    assert sent == [] and saved(exp) == was and measured(exp) == now


def test_an_experiment_generated_without_request_fields_is_not_taken_for_one_generated_with_them(tmp_path, monkeypatch):
    # An experiment that has generated and measured gets model.request: the hash of generate changes, and the
    # generator would keep every record it has, ask the model nothing and hand its unfiltered tests to the new
    # configuration. The pipeline stops instead, and the group generated again sends the fields with every request.
    pytest.importorskip('tree_sitter_javascript')
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival import config as cfg, pipeline
    from test_survival.io import read_json
    from test_survival.js.generators import ktester
    from test_survival.model import openrouter
    repo = tmp_path/'repo'
    (repo/'src').mkdir(parents=True)
    (repo/'test').mkdir()
    (repo/'package.json').write_text(json.dumps(PACKAGE))
    (repo/'src/stats.js').write_text(SOURCE_V1)
    (repo/'index.js').write_text('module.exports = require("./src/stats.js");\n')
    (repo/'test/mean.test.js').write_text(DEV_TEST)
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
    for message, tag in (('t', 'v1'), ('empty input returns 0', None)):
        subprocess.run(['git', '-C', str(repo), 'add', '-A'], check=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', message], check=True)
        if tag:
            subprocess.run(['git', '-C', str(repo), 'tag', tag], check=True)
            (repo/'src/stats.js').write_text(SOURCE_V2)
    monkeypatch.setenv('OPENROUTER_API_KEY', 'no-call-is-made-0f3a')
    sent = []

    def fake_send(self, directory, body, prompt, key):
        sent.append(body.get('provider'))
        head = "```javascript\nconst assert = require('assert');\ndescribe('told', function () {\n"
        if directory.name.startswith('cases-'):
            text = '```json\n[{"group": "plain", "cases": [{"input": [[1, 3]], "expected": "a number"}]}]\n```'
        else:
            text = head+"  it('holds', function () { assert.strictEqual(1, 1); });\n});\n```"
        (directory/'response.md').write_text(text)
        return dict(status='ok', http_status=200), text

    monkeypatch.setattr(openrouter.OpenRouter, '_send', fake_send)
    exp = tmp_path/'exp'
    exp.mkdir()

    def configured(fields=None):
        (exp/'experiment.yaml').write_text(json.dumps({
            'name': 'fields', 'project': {'repo': str(repo), 'language': 'javascript', 'build': 'npm'}, 'anchor': 'v1',
            'range': {'branch': 'main'}, 'javascript': {'dev_runner': 'mocha', 'import_rewrite': {'../index.js': 'tiny-stats'}},
            'scope': {'rule': 'explicit', 'classes': ['src/stats.js']}, 'survival': {'execution': 'batch'},
            'coverage': {'universe': 'production'}, **({'model': {'request': fields}} if fields is not None else {}),
            'generators': [{'name': 'ktester', 'method': 'ktester', 'impl': 'native', 'params': {'fix_tries': 2, 'workers': 1}}]}))
        return cfg.load(exp)

    def state():
        return {path.relative_to(exp).as_posix(): path.read_bytes() for folder in ('generated', 'state', 'results')
                for path in sorted((exp/folder).rglob('*')) if path.is_file() and path.name not in ('run.json', 'run.lock')
                and 'logs' not in path.parts}

    fp8, bf16 = ({'provider': {'quantizations': [value]}} for value in ('fp8', 'bf16'))
    pipeline.run(exp, configured(), no_panel=True, no_progress=True)
    without = len(sent)
    assert without and set(map(str, sent)) == {'None'} and not (exp/'generated/ktester/model-request.json').exists()
    hashes = {stage: read_json(exp/f'state/{stage}.json')['config_hash'] for stage in ('generate', 'survive', 'report')}
    assert read_json(exp/'generated/ktester/rounds.json')['config_hash'] == cfg.stage_hash(configured(), 'generate', 'ktester')
    was, tests = state(), sorted((exp/'generated/ktester/round1/sources').rglob('*.test.js'))
    sent.clear()
    # The fields are added: no request, no record and no test of the experiment is taken for one made with them.
    for _ in range(2):
        with pytest.raises(RuntimeError, match=r'saved rounds of ktester were generated with other model.request fields.*'
                                                 r'--group ktester --force'):
            pipeline.run(exp, configured(fp8), no_panel=True, no_progress=True)
    assert sent == []
    # (The rounds keep the hash of the configuration they were generated with: rounds.json is one of the files.)
    assert {path: data for path, data in state().items() if path.startswith(('generated/', 'results/'))} == \
        {path: data for path, data in was.items() if path.startswith(('generated/', 'results/'))}
    # The group generated again asks for every target again, with the fields in every request, and says so.
    assert pipeline.run(exp, configured(fp8), stage='generate', group='ktester', force=True, no_panel=True, no_progress=True)[-1] == 'generate'
    assert len(sent) == without and all(provider == fp8['provider'] for provider in sent)
    assert read_json(exp/'generated/ktester/model-request.json') == fp8
    assert all(read_json(path)['provider'] == fp8['provider'] for path in (exp/'generated/ktester/round1/runs').rglob('request.json'))
    pipeline.run(exp, configured(fp8), no_panel=True, no_progress=True)
    assert read_json(exp/'state/generate.json')['config_hash'] != hashes['generate'] and len(sent) == without
    assert sorted((exp/'generated/ktester/round1/sources').rglob('*.test.js')) == tests
    # A run that stopped between two targets, before the second asked anything, is not gone on with under other
    # fields: the round would have the tests of one target from 8-bit providers and those of the other from 16-bit ones.
    sent.clear()
    process, begun = ktester.KTesterJavaScript.process, []

    def stopping(self, *arguments):
        begun.append(True)
        if len(begun) == 2:
            raise KeyboardInterrupt
        return process(self, *arguments)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(ktester.KTesterJavaScript, 'process', stopping)
        with pytest.raises(KeyboardInterrupt):
            pipeline.run(exp, configured(fp8), stage='generate', group='ktester', force=True, no_panel=True, no_progress=True)
    one = len(sent)
    assert 0 < one < without and len(list((exp/'generated/ktester/round1/records').iterdir())) == 1
    for fields in (bf16, None):
        with pytest.raises(RuntimeError, match=r'saved rounds of ktester were generated with other model.request fields.*'
                                                 r'--group ktester --force'):
            pipeline.run(exp, configured(fields), no_panel=True, no_progress=True)
    assert len(sent) == one
    # With its own fields the round is gone on with: the second target is asked for, the first is kept.
    pipeline.run(exp, configured(fp8), no_panel=True, no_progress=True)
    assert len(sent) == without and all(provider == fp8['provider'] for provider in sent)


def test_ktester_sends_the_configured_answer_length(tmp_path):
    from test_survival.config import stage_hash
    from test_survival.js.generators.ktester import KTesterJavaScript
    def settings(**params):
        return validate(javascript(generators=[{'name': 'k', 'method': 'ktester', 'impl': 'native', 'params': params}]))
    def sent(config):
        return KTesterJavaScript(tmp_path, config, config['generators'][0]).request()['max_tokens']
    plain, longer = settings(), settings(max_tokens=65536)
    assert (sent(plain), sent(longer)) == (16384, 65536)
    # Left out it stays out of the configuration, so experiments made before it keep their hashes.
    assert 'max_tokens' not in plain['generators'][0]['params']
    assert stage_hash(plain, 'generate') != stage_hash(longer, 'generate')
    with pytest.raises(ConfigError, match=r'params.max_tokens'):
        settings(max_tokens=0)
    with pytest.raises(ConfigError, match=r'params.max_tokens: for the native JavaScript KTester only'):
        validate({'name': 'j', 'project': {'repo': '/p'}, 'anchor': 'v1',
                  'generators': [{'name': 'k', 'method': 'ktester', 'impl': 'author-tool', 'tool_path': '/t', 'params': {'max_tokens': 65536}}]})


def test_a_ktester_round_of_another_answer_length_is_not_kept(tmp_path, monkeypatch):
    # Each answer at 16,384 is cut off before its test, each at 65,536 has it.
    pytest.importorskip('tree_sitter_javascript')
    if not shutil.which('node') or not shutil.which('npm'):
        pytest.skip('Node.js and npm are required')
    from test_survival import config as cfg, pipeline
    from test_survival.io import read_json, write_json
    from test_survival.model import openrouter
    repo = tmp_path/'repo'
    for name, text in {'package.json': json.dumps(PACKAGE), 'src/stats.js': SOURCE_V1, 'test/mean.test.js': DEV_TEST,
                       'index.js': 'module.exports = require("./src/stats.js");\n'}.items():
        (repo/name).parent.mkdir(parents=True, exist_ok=True)
        (repo/name).write_text(text)
    for command in (['init', '-q', '-b', 'main'], ['add', '-A'],
                    ['-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 't'], ['tag', 'v1']):
        subprocess.run(['git', '-C', str(repo), *command], check=True)
    monkeypatch.setenv('OPENROUTER_API_KEY', 'no-call-is-made-0f3a')
    sent = []

    def fake_send(self, directory, body, prompt, key):
        sent.append(body['max_tokens'])
        head = "```javascript\nconst assert = require('assert');\ndescribe('told', function () {\n"
        if directory.name.startswith('cases-'):
            text = '```json\n[{"group": "plain", "cases": [{"input": [[1, 3]], "expected": "a number"}]}]\n```'
        elif directory.name == 'init' or body['max_tokens'] == 16384:
            text = head+'});\n```'
        else:
            text = head+"  it('works', function () { assert.strictEqual(1, 1); });\n});\n```"
        (directory/'response.md').write_text(text)
        return dict(status='ok', http_status=200), text

    monkeypatch.setattr(openrouter.OpenRouter, '_send', fake_send)
    exp = tmp_path/'exp'
    exp.mkdir()

    def run(limit=None, **options):
        sent.clear()
        (exp/'experiment.yaml').write_text(json.dumps({
            'name': 'longer', 'project': {'repo': str(repo), 'language': 'javascript', 'build': 'npm'}, 'anchor': 'v1',
            'range': {'branch': 'main'}, 'javascript': {'dev_runner': 'mocha', 'import_rewrite': {'../index.js': 'tiny-stats'}},
            'scope': {'rule': 'explicit', 'classes': ['src/stats.js']}, 'survival': {'execution': 'batch'},
            'coverage': {'universe': 'production'},
            'generators': [{'name': 'k', 'method': 'ktester', 'impl': 'native',
                            'params': {'fix_tries': 0, 'workers': 1, **({'max_tokens': limit} if limit else {})}}]}))
        pipeline.run(exp, cfg.load(exp), no_panel=True, no_progress=True, **(options or dict(until='generate')))
        return list(sent)

    directory = exp/'generated/k/round1'

    def refused(limit=None):
        was = {path: path.read_bytes() for path in sorted((exp/'generated').rglob('*')) if path.is_file()}
        with pytest.raises(RuntimeError, match=r'generated/k/round1 was generated with another params.max_tokens.*--group k --force'):
            run(limit)
        assert sent == [] and was == {path: path.read_bytes() for path in sorted((exp/'generated').rglob('*')) if path.is_file()}

    first = run()
    assert set(first) == {16384} and read_json(directory/'targets.json')['max_tokens'] == 16384
    # An ended round, also one of the version before, which did not say its limit.
    refused(65536)
    said = {key: value for key, value in read_json(directory/'targets.json').items() if key != 'max_tokens'}
    write_json(directory/'targets.json', said)
    refused(65536)
    # The limit written out is the one it had without the option: the round is kept.
    assert run(16384) == [] and run() == []
    # One that stopped after its first target.
    ended = [directory/'generation.json', exp/'generated/k/rounds.json', sorted((directory/'records').iterdir())[-1]]
    for path in ended:
        path.unlink()
    refused(65536)
    again = run(65536, stage='generate', group='k', force=True)
    assert again == [65536]*len(first) and all(record['integrated_tests'] == 1 for record in read_json(directory/'generation.json'))
    assert run(65536) == []
    # And with the option removed again.
    refused()
    # A round that says no limit but has its requests goes by those.
    write_json(directory/'targets.json', said)
    assert run(65536) == []


def test_ktester_repairs_a_file_no_further_at_the_pass_rate_of_the_author_tool(tmp_path, monkeypatch):
    from test_survival.config import KTESTER_REPAIR_RULE, STAGES, stage_inputs
    from test_survival.js.generators import ktester
    results = []

    class Adapter:
        def place_generated(self, index, group, files):
            return tmp_path, dict(files)

        def production_files(self, root):
            return []

        def root(self, index):
            return tmp_path

        def run_tests(self, *args, **kwargs):
            passed, failed, *slow = results.pop(0)
            units = {f'p{i}': dict(title=f'suite > p{i}', state='pass', message=None) for i in range(passed)}
            units.update({f'f{i}': dict(title=f'suite > f{i}', state='fail', message='1 !== 2') for i in range(failed)})
            units.update({name: dict(title=f'suite > {name}', state='fail', message='Timeout of 2000ms exceeded.') for name in slow})
            return dict(load_errors={}, timeouts={}, crashes={}, units=units)

    generator = object.__new__(ktester.KTesterJavaScript)
    generator.exp, generator.adapter, generator.params = tmp_path, Adapter(), {'fix_tries': 3}
    asked = []
    prompts = []

    def call(folder, prompt, calls, temperature=None):
        asked.append(folder.name)
        prompts.append(prompt)
        return '```javascript\nrepaired\n```'

    monkeypatch.setattr(generator, 'call', call)
    monkeypatch.setattr(ktester, 'retarget_requires', lambda code, *args, **kwargs: code)
    values = dict(usage='', variable='stats', loads='stats', specifier="'stats'")

    def repair(*runs, first='first'):
        results[:] = runs
        asked.clear()
        prompts.clear()
        code, history = generator.repair(tmp_path/'runs'/str(len(runs)), 'a.f', first, values, [], [], 'a.js', {}, 'a.f.test.js')
        assert results == []
        return code, history, list(asked)

    # Nine of ten pass: the file passed, as a test class does for the author tool, and its failing test stays.
    assert repair((9, 1)) == ('first', [dict(flag='pass', passrate=0.9), dict(chosen=0, flag='pass', passrate=0.9)], [])
    assert repair((10, 0))[1:] == ([dict(flag='pass', passrate=1.0), dict(chosen=0, flag='pass', passrate=1.0)], [])
    # Below it the model repairs the file, and no more once a version is there: 17 of 19 is written 0.8947, 8999 of 10000 0.8999.
    code, history, calls = repair((17, 2), (19, 1))
    assert code.strip() == 'repaired' and calls == ['repair-0']
    assert history == [dict(flag='run-error', passrate=0.8947), dict(flag='pass', passrate=0.95), dict(chosen=1, flag='pass', passrate=0.95)]
    # The share of the tests that pass decides, not the number as the history writes it: 1,808 of 2,009 is written 0.9
    # and is below nine in ten. The file is repaired, and the repair with nine of ten is the version kept, though
    # both are written 0.9 and the other came first.
    code, history, calls = repair((1808, 201), (9, 1))
    assert code.strip() == 'repaired' and calls == ['repair-0']
    assert history == [dict(flag='run-error', passrate=0.9), dict(flag='pass', passrate=0.9), dict(chosen=1, flag='pass', passrate=0.9)]
    # So is the better of two versions that never get there: 80,001 of 100,000 and four of five are both written 0.8.
    code, history, calls = repair((4, 1), (80001, 19999), (1, 1), (1, 1))
    assert code.strip() == 'repaired' and history[-1] == dict(chosen=1, flag='run-error', passrate=0.8)
    # A file that never gets there is repaired fix_tries times, and the first of the best versions is kept.
    code, history, calls = repair((5, 5), (8, 2), (7, 3), (8, 2))
    assert calls == ['repair-0', 'repair-1', 'repair-2'] and history[-1] == dict(chosen=1, flag='run-error', passrate=0.8)
    assert [(tmp_path/'runs/4/versions'/f'{number}.test.js').read_text().strip() for number in range(4)] == ['first', *['repaired']*3]

    # A test that timed out is removed only from a file that is repaired further. Nine of ten with the tenth timed
    # out: the file passed, nothing is removed or asked, and the test stays in it as any failing test does.
    slow = "describe('suite', function () {\n  it('p0', function () {});\n  it('slow', function (done) {});\n});\n"
    assert repair((9, 0, 'slow'), first=slow) == (slow, [dict(flag='pass', passrate=0.9), dict(chosen=0, flag='pass', passrate=0.9)], [])
    # Below nine in ten the test goes first. Where that brings the file there, the model is not asked ...
    code, history, calls = repair((17, 1, 'slow'), (17, 1), first=slow)
    assert "it('p0'" in code and 'slow' not in code and calls == []
    assert history == [dict(flag='run-error', passrate=0.8947), dict(flag='pass', passrate=0.9444), dict(chosen=1, flag='pass', passrate=0.9444)]
    # ... and where it does not, the model repairs the file without it.
    code, history, calls = repair((8, 1, 'slow'), (8, 1), (9, 0), first=slow)
    assert code.strip() == 'repaired' and calls == ['repair-0'] and "it('p0'" in prompts[0] and 'slow' not in prompts[0]
    assert history == [dict(flag='run-error', passrate=0.8), dict(flag='pass', passrate=1.0), dict(chosen=1, flag='pass', passrate=1.0)]

    # The rule is part of what a JavaScript KTester group generated, and of nothing else.
    project = {'repo': str(tmp_path), 'language': 'javascript', 'build': 'npm'}
    groups = [{'name': 'k', 'method': 'ktester', 'impl': 'native'}, {'name': 'o', 'method': 'ouedraogo', 'impl': 'native'}]
    config = validate(javascript(project=project, generators=groups))

    def stages(config, name=None):
        return {stage for stage in STAGES
                if stage_inputs(config, stage, name if stage == 'generate' else None).get('ktester_repair_rule') == KTESTER_REPAIR_RULE}

    assert stages(config, 'k') == set(STAGES)-{'prepare', 'scope'}
    assert 'generate' not in stages(config, 'o')
    assert stages(validate(javascript(project=project, generators=groups[1:]))) == set()
    java = validate({'name': 'j', 'anchor': 't', 'project': {'repo': str(tmp_path)},
                     'generators': [{'name': 'k', 'method': 'ktester', 'tool_path': str(tmp_path)}]})
    assert not any('ktester_repair_rule' in stage_inputs(java, stage, 'k' if stage == 'generate' else None) for stage in STAGES)
