"""Counting generated tests at the end of generate, without running them."""
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_survival.config import validate
from test_survival.io import read_csv, read_json, write_json
from test_survival.js.stages import population as js_population
from test_survival.stages import population

# conftest.py replaces the JDK parser for unit tests; these tests use the real one.
REAL_INVENTORY = population.Counter.inventory

PARSED = '''package p;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
class ATest {
  @Test void one() { int x = 1; }
  @ParameterizedTest void two(int a) { }
  void helper() { }
  static class Inner { @Test void three() { } }
}
'''
# One syntax error: the parser rejects the file, the @Test pattern still counts it.
BROKEN = '''package p;
import org.junit.jupiter.api.Test;
class BTest {
  @Test void four() { int x = ; }
  @Test
  public void five() { assert true; }
}
'''
SUPPORT = 'package p;\nclass Support { int value() { return 1; } }\n'
NOTHING = 'package p;\nclass Nothing { void x( }\n'


def counter(exp, monkeypatch, execute):
    config = validate(dict(name='count', anchor='t', project=dict(repo=str(exp), test_framework='junit5')))
    monkeypatch.setattr(population.Counter, 'inventory', REAL_INVENTORY)
    result = population.Counter(exp, config)
    monkeypatch.setattr(result.adapter, 'runner', SimpleNamespace(execute=execute, path=lambda path: str(path)))
    return result


def sources(exp, files):
    root = exp/'generated/o/round1/sources'
    for name, text in files.items():
        (root/name).parent.mkdir(parents=True, exist_ok=True)
        (root/name).write_text(text)
    return root, sorted(root/name for name in files)


def test_inventory_reads_test_methods_of_every_class_by_file(tmp_path, monkeypatch):
    root, paths = sources(tmp_path, {'p/ATest.java': PARSED})
    rows = [['C', 'p.ATest', 'CLASS', 'true', '', str(paths[0])],
            ['M', 'p.ATest', 'one', 'plain', 'true', 'one()', '', '5', 'h1'],
            ['M', 'p.ATest', 'helper', '', 'true', 'helper()', '', '7', 'h2'],
            ['C', 'p.ATest$Inner', 'CLASS', 'false', '', str(paths[0])],
            ['M', 'p.ATest$Inner', 'three', 'plain', 'false', 'three()', '', '8', 'h3']]
    def execute(command, cwd, log, timeout):
        assert command[-2:] == [str(root), 'junit5']
        Path(log).write_text(''.join('\t'.join(r)+'\n' for r in rows))
        return dict(exit_code=0)
    c = counter(tmp_path, monkeypatch, execute)
    assert c.inventory(root, tmp_path/'inventory.tsv') == {'generated/o/round1/sources/p/ATest.java': [
        dict(cls='p.ATest', name='one', kind='plain', body_hash='h1'),
        dict(cls='p.ATest$Inner', name='three', kind='plain', body_hash='h3')]}
    monkeypatch.setattr(c.adapter.runner, 'execute', lambda *args: dict(exit_code=1))
    assert c.inventory(root, tmp_path/'inventory.tsv') is None


@pytest.mark.skipif(shutil.which('java') is None, reason='needs a JDK')
def test_files_the_parser_rejects_fall_back_to_the_test_pattern(tmp_path, monkeypatch):
    root, paths = sources(tmp_path, {'p/ATest.java': PARSED, 'p/BTest.java': BROKEN,
                                     'p/Support.java': SUPPORT, 'p/Nothing.java': NOTHING})
    calls = []
    def execute(command, cwd, log, timeout):
        calls.append(command[-2])
        Path(log).parent.mkdir(parents=True, exist_ok=True)
        with open(log, 'w') as out:
            return dict(exit_code=subprocess.run(command, stdout=out, stderr=subprocess.DEVNULL, timeout=120).returncode)
    work = tmp_path/'work'
    records = counter(tmp_path, monkeypatch, execute).count(root, paths, work)
    # The whole folder fails, so every file is parsed on its own.
    assert calls == [str(root), *map(str, paths)]
    by_file = {Path(r['file']).name: r for r in records}
    assert {name: r['counted_by'] for name, r in by_file.items()} == {
        'ATest.java': 'parse', 'BTest.java': 'pattern', 'Support.java': 'parse', 'Nothing.java': 'none'}
    assert [(m['cls'], m['method'], m['kind']) for m in by_file['ATest.java']['methods']] == [
        ('p.ATest', 'one', 'plain'), ('p.ATest', 'two', 'parameterized'), ('p.ATest$Inner', 'three', 'plain')]
    assert [(m['cls'], m['method']) for m in by_file['BTest.java']['methods']] == [('p.BTest', 'four'), ('p.BTest', 'five')]
    assert by_file['Support.java']['methods'] == by_file['Nothing.java']['methods'] == []
    # The pattern hashes a body the way the parser does, so duplicates match across both.
    assert population.pattern_methods(PARSED)[1][0]['body_hash'] == by_file['ATest.java']['methods'][0]['body_hash']


def javascript(**extra):
    return validate({'name': 'js', 'project': {'repo': '/p', 'language': 'javascript', 'build': 'auto'}, 'anchor': 'v1',
                     'survival': {'execution': 'batch'}, 'generators': [{'name': 'o', 'method': 'ouedraogo', 'impl': 'native'}],
                     **extra})


def test_javascript_tests_are_named_as_the_harness_reports_them():
    # A title built at run time keeps its source text, so such a test is not
    # found by that name in survive and counts as broken from #0.
    text = '''
describe('A', () => {
  it('x', () => {});
  describe('B', function () { it('y', () => {}); it('y', () => {}); });
  for (const n of [1, 2]) { it(`n=${n}`, () => {}); }
});
test('z', () => {});
'''
    assert [row['id'] for row in js_population.units('round1/sources/a.test.js', text)] == [
        'round1/sources/a.test.js::A > x', 'round1/sources/a.test.js::A > B > y',
        'round1/sources/a.test.js::A > B > y #2', 'round1/sources/a.test.js::A > n=${n}',
        'round1/sources/a.test.js::z']


def test_javascript_rounds_count_every_test_and_list_files_without_one(tmp_path):
    config = javascript()
    group = tmp_path/'generated/o'
    first, second = group/'round1', group/'round2'
    for directory, files in [(first, {'a.test.js': "it('one', () => {});\nit('two', () => { broken( });\n",
                                      'helper.js': 'module.exports = 1;\n', 'stale.test.js': "it('old', () => {});\n"}),
                             (second, {'b.test.js': "describe('B', () => { it('three', () => {}); });\n"})]:
        for name, text in files.items():
            (directory/'sources'/name).parent.mkdir(parents=True, exist_ok=True)
            (directory/'sources'/name).write_text(text)
    returned = [first/'sources/a.test.js', first/'sources/helper.js']
    kept, funnel = js_population.count_round(tmp_path, config, config['generators'][0], first, [], returned)
    assert funnel == dict(files=2, files_with_tests=1, tests=2, kept=2, uncountable=['round1/sources/helper.js'])
    assert [row['title'] for row in kept] == ['one', 'two']
    write_json(group/'rounds.json', dict(rounds=[dict(directory='round1'), dict(directory='round2')]))
    write_json(tmp_path/'dev/js-dev-units.json', dict(dev=[dict(id='test/d.js::d', file='test/d.js', title='d')]))
    assert js_population.freeze(tmp_path, config) == 'Frozen: dev=1, o=3'
    frozen = read_json(tmp_path/'results/frozen-denominators.json')
    assert [row['id'] for row in frozen['o']] == ['round1/sources/a.test.js::one', 'round1/sources/a.test.js::two',
                                                  'round2/sources/b.test.js::B > three']
    assert [row['round'] for row in read_csv(tmp_path/'results/llm-tests.csv')] == ['round1', 'round1', 'round2']
    assert '| o | round2 | 1 | 1 | 1 |' in (tmp_path/'population/funnel.md').read_text()
