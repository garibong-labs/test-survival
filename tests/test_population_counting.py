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
    # A title built at run time keeps its source text and, when it is a
    # template, gets a pattern that survive matches the reported tests with.
    text = '''
describe('A', () => {
  it('x', () => {});
  describe('B', function () { it('y', () => {}); it('y', () => {}); });
  for (const n of [1, 2]) { it(`n=${n}`, () => {}); }
  it(name, () => {});
});
test('z', () => {});
'''
    rows = js_population.units('round1/sources/a.test.js', text)
    assert [row['id'] for row in rows] == [
        'round1/sources/a.test.js::A > x', 'round1/sources/a.test.js::A > B > y',
        'round1/sources/a.test.js::A > B > y #2', 'round1/sources/a.test.js::A > n=${n}',
        'round1/sources/a.test.js::A > name', 'round1/sources/a.test.js::z']
    assert [row.get('patterns') for row in rows] == [None, None, None, [None, r'n=[\s\S]*'], None, None]
    assert rows[3]['titles'] == ['A', 'n=${n}']


def test_javascript_tests_that_never_run_are_not_counted():
    text = '''
describe('A', () => {
  it('runs', () => {});
  it.only('only', () => {});
  it.skip('skipped', () => {});
  xit('crossed', () => {});
  it('pending');
  it('pending too' /* later */);
  it(/* a note */ 'noted', () => {});
  describe.skip('S', () => { it('in a skipped suite', () => {}); });
  xdescribe('X', () => { it('in a crossed suite', () => {}); });
});
'''
    # Comments are not arguments: neither a title nor a callback.
    assert [row['title'] for row in js_population.units('a.test.js', text)] == ['A > runs', 'A > only', 'A > noted']


def test_node_tap_files_count_the_leaf_subtests():
    text = '''
const test = require('tap').test;
test('mean', function (t) {
  t.test('two numbers', function (t) { t.end(); });
  for (const c of cases) t.test(`case ${c.n}`, (t) => t.end());
  t.end();
});
test('leaf', (t) => t.end());
test('todo');
t.skip('skipped', (t) => t.end());
'''
    rows = js_population.units('test/mean.test.js', text, 'tap')
    assert [row['id'] for row in rows] == ['test/mean.test.js::mean > two numbers', 'test/mean.test.js::mean > case ${c.n}',
                                           'test/mean.test.js::leaf']
    assert [bool(row.get('patterns')) for row in rows] == [False, True, False]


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


def test_javascript_titles_decode_escapes_without_evaluating_source():
    text = r"""it('doesn\'t', f); it("a\\b \u0041\x42\u{43}", f); it(`back\`tick`, f); it(`n=${n}`, f);"""
    assert [row['title'] for row in js_population.units('a.test.js', text)] == [
        "doesn't", 'a\\b ABC', 'back`tick', 'n=${n}']


def test_a_round_generated_before_counting_is_counted_from_its_generation_record(tmp_path):
    config = javascript()
    directory = tmp_path/'generated/o/round1'
    (directory/'sources').mkdir(parents=True)
    (directory/'sources/kept.test.js').write_text("it('kept', () => {});\n")
    # Left behind by an earlier, wider scope; the generation record does not list it.
    (directory/'sources/retired.test.js').write_text("it('retired', () => {});\n")
    write_json(directory/'generation.json', [dict(file='generated/o/round1/sources/kept.test.js', calls=[]), dict(file=None, calls=[])])
    write_json(tmp_path/'generated/o/rounds.json', dict(rounds=[dict(directory='round1')], stopped='max-rounds'))
    write_json(tmp_path/'dev/js-dev-units.json', dict(dev=[]))
    js_population.freeze(tmp_path, config)
    assert [r['id'] for r in read_json(tmp_path/'results/frozen-denominators.json')['o']] == ['round1/sources/kept.test.js::kept']
    # TestPilot records its files in one list; an empty list counts nothing.
    (directory/'population.json').unlink()
    write_json(directory/'generation.json', dict(files=[], calls=[]))
    js_population.freeze(tmp_path, config)
    assert read_json(tmp_path/'results/frozen-denominators.json')['o'] == []


def test_a_group_only_javascript_generation_leaves_the_freeze_to_the_last_group(tmp_path, monkeypatch):
    from test_survival.io import write_csv
    from test_survival.js.stages import generate
    config = javascript(generators=[{'name': 'o', 'method': 'ouedraogo', 'impl': 'native'},
                                    {'name': 'k', 'method': 'ktester', 'impl': 'native'}])
    write_csv(tmp_path/'dev/dev-denominator.csv', [], ['id'])
    write_json(tmp_path/'dev/js-dev-units.json', dict(dev=[]))
    calls = []
    class Generator:
        def __init__(self, exp, config, group):
            self.exp, self.name = exp, group['name']
        def generate(self, round_no):
            calls.append(self.name)
            path = self.exp/'generated'/self.name/f'round{round_no}/sources/{self.name}.test.js'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"it('{self.name}', () => {{}});\n")
            return SimpleNamespace(files=[path], calls=[])
    monkeypatch.setattr(generate, 'IMPLEMENTATIONS', {'ouedraogo': Generator, 'ktester': Generator})
    assert 'once every group is generated' in generate.run(tmp_path, config, group='o')
    assert not (tmp_path/'results/frozen-denominators.json').exists()
    # The next full run reuses group o without another model call.
    assert 'Frozen: dev=0, o=1, k=1' in generate.run(tmp_path, config)
    assert calls == ['o', 'k']


def test_overloads_sharing_a_name_are_audited_and_left_out(tmp_path):
    config = validate(dict(name='count', anchor='t', project=dict(repo=str(tmp_path), test_framework='junit5'),
                           generators=[dict(name='o', method='ouedraogo', impl='native')]))
    directory = tmp_path/'generated/o/round1'
    (directory/'sources/ZSL').mkdir(parents=True)
    (directory/'sources/ZSL/OverTest.java').write_text('''package p;
class OverTest {
  @Test void works() { int a = 1; }
  @Test void works(TestInfo info) { int b = 2; }
  @Test void other() { int c = 3; }
}
''')
    from test_survival.io import write_csv
    write_csv(tmp_path/'dev/dev-denominator.csv', [], ['class', 'method', 'kind'])
    kept, funnel = population.count_round(tmp_path, config, config['generators'][0], directory)
    assert [row['method'] for row in kept] == ['other']
    assert funnel['ambiguous'] == ['generated/o/round1/sources/ZSL/OverTest.java|p.OverTest|works']
    assert (funnel['methods'], funnel['ambiguous_methods'], funnel['kept_this_round']) == (3, 2, 1)
    assert funnel['per_prompt']['ZSL'] == dict(files=1, files_with_tests=1, methods=3, duplicates=0, ambiguous=2, kept=1)


@pytest.mark.parametrize('other_first', [True, False])
def test_an_overload_does_not_own_a_body_whatever_the_declaration_order(tmp_path, other_first):
    config = validate(dict(name='count', anchor='t', project=dict(repo=str(tmp_path), test_framework='junit5'),
                           generators=[dict(name='o', method='ouedraogo', impl='native')]))
    directory = tmp_path/'generated/o/round1'
    (directory/'sources/ZSL').mkdir(parents=True)
    other = '  @Test void other() { int a = 1; }\n'
    overloads = '  @Test void works() { int a = 1; }\n  @Test void works(TestInfo info) { int b = 2; }\n'
    (directory/'sources/ZSL/OverTest.java').write_text('package p;\nclass OverTest {\n'+(other+overloads if other_first else overloads+other)+'}\n')
    from test_survival.io import write_csv
    write_csv(tmp_path/'dev/dev-denominator.csv', [], ['class', 'method', 'kind'])
    kept, funnel = population.count_round(tmp_path, config, config['generators'][0], directory)
    assert [row['method'] for row in kept] == ['other']
    assert (funnel['ambiguous_methods'], funnel['duplicates'], funnel['kept_this_round']) == (2, 0, 1)


def test_javascript_titles_with_any_unicode_escape_are_saved_as_node_reads_them(tmp_path):
    config = javascript()
    directory = tmp_path/'generated/o/round1'
    (directory/'sources').mkdir(parents=True)
    literals = [r"'\uD83D\uDE00 pair'", r"'\u{1F600} code point'", r"'\uD83D lone'", r"'\u{110000} out of range'"]
    (directory/'sources/a.test.js').write_text(''.join(f'it({literal}, () => {{}});\n' for literal in literals))
    kept, _ = js_population.count_round(tmp_path, config, config['generators'][0], directory, [])
    saved = [row['title'] for row in read_json(directory/'population.json')['kept']]
    assert saved == [row['title'] for row in kept] == ['😀 pair', '😀 code point', '\\uD83D lone', '\\u{110000} out of range']
    if shutil.which('node'):
        # Node reads the first two the same way; the harness reports those titles.
        script = 'process.stdout.write(JSON.stringify(['+','.join(literals[:2])+']))'
        import json
        assert json.loads(subprocess.check_output(['node', '-e', script])) == saved[:2]
