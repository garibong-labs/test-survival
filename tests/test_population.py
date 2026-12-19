from types import SimpleNamespace

from test_survival.config import validate
from test_survival.io import read_json, write_csv
from test_survival.policy.pools import pool_config
from test_survival.stages.population import count_round, normalize_funnel, pattern_methods

from conftest import UNPARSEABLE


def config_for(tmp_path, **extra):
    return validate(dict(name='count', anchor='t', project={'repo':str(tmp_path)},
                         generators=[dict(name='o', method='ouedraogo', impl='native')], **extra))


def source(directory, name, text):
    path = directory/'sources/A/ZSL'/name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_every_generated_test_is_counted_without_running_it(tmp_path):
    config = config_for(tmp_path)
    write_csv(tmp_path/'dev/dev-denominator.csv', [dict(id=1)], ['id'])
    directory = tmp_path/'generated/o/round1'
    source(directory, 'ATest.java', 'package p;\nclass ATest {\n @Test void one() { fail(); }\n @Test void two() { x(); }\n void helper() {}\n}\n')
    # A compile failure is still counted: survive judges it broken at #0.
    source(directory, 'BTest.java', 'package p;\nclass BTest {\n @Test void three() { Missing.call(); }\n}\n')
    source(directory, 'CTest.java', 'package p;\nclass CTest {\n @Test void duplicate() { fail(); }\n @Test void one() { fail(); }\n}\n')
    source(directory, 'Helper.java', 'package p;\nclass Helper {}\n')
    kept, funnel = count_round(tmp_path, config, config['generators'][0], directory)
    assert [(t['class'], t['method']) for t in kept] == [('p.ATest', 'one'), ('p.ATest', 'two'), ('p.BTest', 'three')]
    assert all(t['id'] == f"{t['file']}|{t['class']}|{t['method']}" and t['counted_by'] == 'parse' for t in kept)
    assert (funnel['files'], funnel['files_with_tests'], funnel['methods'], funnel['duplicates'], funnel['total_kept']) == (4, 3, 5, 2, 3)
    # A file without tests that the parser reads is a helper, not an uncountable file.
    assert funnel['uncountable'] == []
    assert funnel['per_prompt']['ZSL']['kept'] == 3
    assert read_json(directory/'funnel.json') == funnel


def test_a_file_the_parser_rejects_is_counted_by_its_test_annotations(tmp_path):
    config = config_for(tmp_path)
    write_csv(tmp_path/'dev/dev-denominator.csv', [], ['id'])
    directory = tmp_path/'generated/o/round1'
    source(directory, 'ATest.java', 'package p;\nclass ATest {\n @Test void ok() { a(); }\n}\n')
    source(directory, 'BTest.java', UNPARSEABLE+'\npackage p;\npublic class BTest {\n @Test\n public void broken() { int x = ; }\n'
                                    ' @ParameterizedTest @ValueSource(ints = {1, 2}) void each(int i) {\n')
    source(directory, 'CTest.java', UNPARSEABLE+'\nclass CTest { void notATest( }\n')
    kept, funnel = count_round(tmp_path, config, config['generators'][0], directory)
    assert [(t['class'], t['method'], t['kind'], t['counted_by']) for t in kept] == [
        ('p.ATest', 'ok', 'plain', 'parse'), ('p.BTest', 'broken', 'plain', 'pattern'), ('p.BTest', 'each', 'parameterized', 'pattern')]
    assert (funnel['parsed_files'], funnel['pattern_files'], funnel['uncountable_files']) == (1, 1, 1)


def test_counts_are_reused_until_a_source_changes(tmp_path, monkeypatch):
    from test_survival.stages import population
    config = config_for(tmp_path)
    write_csv(tmp_path/'dev/dev-denominator.csv', [], ['id'])
    directory = tmp_path/'generated/o/round1'
    path = source(directory, 'ATest.java', 'class ATest { @Test void a() { a(); } }')
    count_round(tmp_path, config, config['generators'][0], directory)
    calls = []
    original = population.Counter.count
    monkeypatch.setattr(population.Counter, 'count', lambda self, *args: calls.append(1) or original(self, *args))
    count_round(tmp_path, config, config['generators'][0], directory)
    assert not calls
    path.write_text('class ATest { @Test void a() { a(); } @Test void b() { b(); } }')
    kept, _ = count_round(tmp_path, config, config['generators'][0], directory)
    assert calls and [t['method'] for t in kept] == ['a', 'b']


def test_pattern_finds_annotated_methods_with_modifiers_and_arguments():
    cls, methods = pattern_methods('package a.b;\n@Disabled class T {\n'
                                   '  @org.junit.jupiter.api.Test\n  @DisplayName("x (y)")\n  public static <T> void generic() {}\n'
                                   '  @RepeatedTest(3) void repeated() {}\n  @TestFactory Stream<DynamicTest> factory() {}\n}')
    assert cls == 'a.b.T'
    assert [(m['name'], m['kind']) for m in methods] == [('generic', 'plain'), ('repeated', 'test-template'), ('factory', 'test-factory')]


def test_pool_config_keeps_the_developer_runs(tmp_path):
    config = config_for(tmp_path, dev={'stable_runs': 2})
    effective = pool_config(SimpleNamespace(execution_config=config), dict(group='o', sha='point'))
    assert effective['dev']['stable_runs'] == 2 and effective['anchor'] == 'point'


def test_old_funnel_read_preserves_source_and_explicit_new_counts():
    old={'stable_3_of_3':12,'kept':10};before=dict(old)
    assert normalize_funnel(old)=={**old,'stable_runs':3,'stable_passed':12}
    assert old==before
    assert normalize_funnel({**old,'stable_runs':1,'stable_passed':8})['stable_passed']==8
