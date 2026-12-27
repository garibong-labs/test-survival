from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from test_survival.config import load
from test_survival.dev_results import file_hash
from test_survival.importer import import_experiment
from test_survival.io import resolve_path, read_bytes, read_csv, read_json, write_csv, write_json
from test_survival.pipeline import PipelineError
from test_survival.rules.dev_denominator import denominator_file, frozen_method
from test_survival.stages import cover, population, survive


@pytest.fixture
def experiments(tmp_path, monkeypatch):
    source, target = tmp_path/'old', tmp_path/'new'
    raw = dict(name='weekly', project={'repo': str(tmp_path/'repo')}, anchor='t',
               range={'skip_untouched': 'main-sources'},
               dev={'groups': [{'name': 'dev-all', 'denominator': 'project'},
                               {'name': 'dev-scope', 'denominator': 'coverage-scoped', 'derive_from': 'dev-all'},
                               {'name': 'local', 'denominator': 'scope-targeted'}]},
               generators=[{'name': 'llm', 'method': 'ouedraogo', 'impl': 'native'}])
    methods = [frozen_method({'class': 'p.T', 'method': m, 'kind': 'plain'}) for m in ('one', 'two')]
    commits = [dict(index=i, sha=f'sha{i}', date='2026-01-01', subject='change',
                    **{'changes-src-main': 'no' if i == 2 else 'yes', 'changes-pom': 'no'}) for i in (1, 2, 3)]
    for exp in (source, target):
        exp.mkdir()
        settings = deepcopy(raw)
        if exp == target:
            settings['dev']['groups'] = [settings['dev']['groups'][1], settings['dev']['groups'][0],
                                         {'name': 'local', 'denominator': 'project'}]
        (exp/'experiment.yaml').write_text(yaml.safe_dump(settings))
        config = load(exp)
        path = exp/'dev/src-test-t/java/p/T.java'
        path.parent.mkdir(parents=True)
        path.write_text('package p; class T { void one() {} void two() {} }')
        write_csv(exp/'dev/dev-methods-all.csv', [{'class': 'p.T', 'method': m, 'kind': 'plain', 'stable': 'yes'} for m in ('one', 'two')], ['class', 'method', 'kind', 'stable'])
        frozen = {'dev-all': methods, 'dev-scope': methods[1:], 'local': methods[:1], 'llm': []}
        write_json(exp/'results/frozen-denominators.json', frozen)
        write_json(exp/'results/denominators.json', {g: len(ms) for g, ms in frozen.items()})
        for i, group in enumerate(config['dev']['groups']):
            write_csv(exp/denominator_file(group, i), [{k: r[k] for k in ('class', 'method', 'kind')} for r in frozen[group['name']]], ['class', 'method', 'kind'])
        write_json(exp/'results/anchor.json', {'sha': 'anchor', 'date': '2026-01-01'})
        write_csv(exp/'results/commits.csv', commits, list(commits[0]))
        write_json(exp/'results/commit-paths.json', {'1': ['src/main/java/A.java'], '2': ['README.md'], '3': ['src/main/java/A.java']})
        for i in (1, 2, 3):
            write_json(exp/f'results/builds/{i}.json', {'sha': f'sha{i}', 'build': 'ok'})
        write_json(exp/'population/scope.json', {'classes': [{'file': 'src/main/java/A.java'}]})
    calls = []
    class Adapter:
        def __init__(self, exp, config):
            self.exp, self.runner = exp, self
        def setup_runner(self):
            calls.append(('setup',))
        def session(self, stage):
            return nullcontext()
        def run_group(self, index, group, rows, phase='A', *, exact=False):
            calls.append((phase, index, group))
            methods = deepcopy(rows)
            for row in methods:
                row.update(state='fail' if index == 3 and row['method'] == 'two' else 'pass', flaky=False)
            result = dict(index=index, group=group, sha='anchor' if index == 0 else f'sha{index}',
                          status='evaluated', methods=methods, phase=phase, input_sha256='archived-fingerprint',
                          runner_sha256='archived-runner', files=[{'compile': {'exit_code': 0}, 'runs': [], 'methods': methods}])
            write_json(self.exp/f'results/raw/{index}-{group}.json', result)
            return result
        def git(self, *args):
            return 'parent' if args[0] == 'rev-parse' else '--- a/src/main/java/A.java\n+++ b/src/main/java/A.java\n@@ -1 +1 @@\n-old\n+new'
        def coverage(self, index, files, rows, group):
            calls.append(('B', index, group))
            write_csv(self.exp/f'results/coverage/{index}-{group}-lines.csv',
                      [{'file': 'src/main/java/A.java', 'line': 1, 'covered': 'yes' if rows else 'no'}], ['file', 'line', 'covered'])
            (self.exp/f'results/coverage/{index}-{group}.xml').write_text('<coverage/>')
            result = dict(status='evaluated', methods=rows, sha='anchor' if index == 0 else f'sha{index}',
                          input_sha256='archived-fingerprint', runner_sha256='archived-runner')
            write_json(self.exp/f'results/raw-coverage/{index}-{group}.json', result)
            return result
    for stage in (survive, cover):
        monkeypatch.setattr(stage, 'JavaMavenAdapter', Adapter)
    for stage in (survive, cover):
        stage.run(source, load(source))
    calls.clear()
    return source, target, calls


def test_reuses_matching_dev_groups_and_reports_their_source(experiments):
    from test_survival.report.consistency import build
    from test_survival.progress import snapshot
    source, target, calls = experiments
    config = load(target)
    original = {str(p.relative_to(source)): file_hash(p) for p in source.rglob('*') if p.is_file()}
    import_experiment(target, source, 'dev-results')
    provenance = read_json(target/'state/import.json')['dev-results']
    assert set(provenance['groups']) == {'dev-all', 'dev-scope'}
    assert all('local' not in path and 'llm' not in path for path in provenance['files'])
    assert read_csv(target/'dev/dev-denominator.csv')[0]['method'] == 'two'
    assert len(read_csv(target/'dev/dev-all-denominator.csv')) == 2
    assert len(read_csv(target/'dev/local-denominator.csv')) == 1
    assert provenance['source'] == str(source)
    assert provenance['files']['results/raw-derived/1-dev-scope.json']
    assert provenance['files']['results/coverage/0-dev-all.xml']
    for stage in (survive, cover):
        stage.run(target, config)
    executed = [call for call in calls if call[0] != 'setup']
    assert {call[2] for call in executed} == {'llm', 'local'}
    assert {call[0] for call in executed} == {'A', 'B'}
    assert all(file_hash(target/path) == digest for path, digest in provenance['files'].items())
    source_curve = read_csv(source/'results/survival.csv')
    target_curve = read_csv(target/'results/survival.csv')
    for group in ('dev-all', 'dev-scope'):
        assert [r[group+'_alive'] for r in source_curve] == [r[group+'_alive'] for r in target_curve]
    assert read_json(target/'results/survival-consistency.json')['raw_count_matches']
    summary = build(target, config)
    assert summary['imported_dev_results']['source'] == str(source)
    assert summary['imported_dev_results']['groups'] == ['dev-all', 'dev-scope']
    assert summary['final_survivors']['dev-all'] == 1
    assert summary['final_survivors']['dev-scope'] == 0
    # Imported evidence, the anchor record included, is valid with its original runner fingerprint.
    from test_survival.dev_results import imported_file_valid
    assert all(imported_file_valid(target, f'results/raw/0-{g}.json', provenance['files']) for g in ('dev-all',))
    assert original == {str(p.relative_to(source)): file_hash(p) for p in source.rglob('*') if p.is_file()}


def test_cli_dev_results_import_keeps_startup_display_after_writing(experiments, tmp_path, monkeypatch, capsys):
    from test_survival.cli import main
    import test_survival.dev_results as dev_results
    source, target, _ = experiments
    settings = tmp_path/'settings/test-survival/config.toml'
    settings.parent.mkdir(parents=True)
    settings.write_text('[display]\ntimezone = "Asia/Seoul"')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(settings.parent.parent))
    original = {str(p.relative_to(source)): file_hash(p) for p in source.rglob('*') if p.is_file()}
    import_results = dev_results.import_results
    def import_then_edit_settings(*args):
        result = import_results(*args)
        settings.write_text('invalid TOML !')
        return result
    monkeypatch.setattr(dev_results, 'import_results', import_then_edit_settings)
    capsys.readouterr()
    assert main(['import', str(target), '--from', str(source), '--what', 'dev-results']) == 0
    output = capsys.readouterr().out
    assert 'import dev-results:' in output and output.split(' ', 1)[0].endswith('+09:00')
    assert (target/'state/log.txt').read_text().splitlines()[-1].split(' ', 1)[0].endswith('+00:00')
    provenance = read_json(target/'state/import.json')['dev-results']
    assert all(file_hash(target/path) == digest for path, digest in provenance['files'].items())
    assert original == {str(p.relative_to(source)): file_hash(p) for p in source.rglob('*') if p.is_file()}


@pytest.mark.parametrize('change, message', [('repo', 'project repo'), ('anchor', 'anchor sha'),
    ('commits', 'commit sha sequence'), ('skip', 'skip_untouched'), ('tree', 'tree hash'), ('rename', 'tree hash')])
def test_refuses_incompatible_experiments_before_copying(experiments, change, message):
    source, target, _ = experiments
    config = yaml.safe_load((target/'experiment.yaml').read_text())
    if change == 'repo':
        config['project']['repo'] = '/different'
    elif change == 'anchor':
        write_json(target/'results/anchor.json', {'sha': 'other'})
    elif change == 'commits':
        rows = read_csv(target/'results/commits.csv')
        rows[0]['sha'], rows[2]['sha'] = rows[2]['sha'], rows[0]['sha']
        write_csv(target/'results/commits.csv', rows, list(rows[0]))
    elif change == 'skip':
        config['range']['skip_untouched'] = 'none'
    elif change == 'tree':
        (target/'dev/src-test-t/java/p/T.java').write_text('changed')
    else:
        (target/'dev/src-test-t/java/p/T.java').rename(target/'dev/src-test-t/java/p/Other.java')
    (target/'experiment.yaml').write_text(yaml.safe_dump(config))
    before = {str(p.relative_to(target)): p.read_bytes() for p in target.rglob('*') if p.is_file()}
    with pytest.raises(PipelineError, match=message):
        import_experiment(target, source, 'dev-results')
    assert all((target/path).read_bytes() == content for path, content in before.items())
    assert not (target/'results/raw').exists()
    assert not (target/'state/import.json').exists()


def test_no_matching_groups_and_missing_source_anchor_are_clear(experiments):
    source, target, _ = experiments
    resolve_path(source/'results/raw/0-dev-all.json').unlink()
    with pytest.raises(PipelineError, match=r'missing anchor survival result \(index 0\) for dev-all'):
        import_experiment(target, source, 'dev-results')
    settings = yaml.safe_load((target/'experiment.yaml').read_text())
    settings['dev']['groups'] = [{'name': 'different', 'denominator': 'project'}]
    (target/'experiment.yaml').write_text(yaml.safe_dump(settings))
    with pytest.raises(PipelineError, match='no Dev groups'):
        import_experiment(target, source, 'dev-results')


@pytest.mark.parametrize('change, message', [('tree', 'tree hash'), ('record', 'missing or changed'),
                                            ('missing', 'missing or changed'), ('frozen', 'frozen denominator')])
def test_invalidated_import_cannot_silently_skip_measurement(experiments, change, message):
    source, target, calls = experiments
    import_experiment(target, source, 'dev-results')
    if change == 'tree':
        (target/'dev/src-test-t/java/p/T.java').write_text('different')
    elif change == 'record':
        write_json(target/'results/raw/1-dev-all.json', {'methods': []})
    elif change == 'missing':
        (target/'results/raw/1-dev-all.json').unlink()
    else:
        frozen = read_json(target/'results/frozen-denominators.json')
        frozen['dev-all'] = []
        write_json(target/'results/frozen-denominators.json', frozen)
    with pytest.raises(PipelineError, match=message):
        survive.run(target, load(target))
    assert calls == []


def test_counting_keeps_imported_frozen_population(experiments, monkeypatch):
    source, target, _ = experiments
    import_experiment(target, source, 'dev-results')
    original = read_json(target/'results/frozen-denominators.json')['dev-all']
    write_csv(target/'dev/dev-all-denominator.csv', [], ['class', 'method', 'kind'])
    population.freeze(target, load(target))
    assert read_json(target/'results/frozen-denominators.json')['dev-all'] == original


def test_imported_groups_need_no_runner_when_they_are_the_only_groups(experiments, monkeypatch):
    source, target, calls = experiments
    settings = yaml.safe_load((target/'experiment.yaml').read_text())
    settings['generators'] = []
    settings['dev']['groups'] = [g for g in settings['dev']['groups'] if g['name'] != 'local']
    (target/'experiment.yaml').write_text(yaml.safe_dump(settings))
    frozen = read_json(target/'results/frozen-denominators.json')
    write_json(target/'results/frozen-denominators.json', {g: frozen[g] for g in ('dev-all', 'dev-scope')})
    import_experiment(target, source, 'dev-results')
    for stage in (survive, cover):
        stage.run(target, load(target))
    assert calls == []


def test_scope_preserves_imported_populations_without_remeasuring_coverage(experiments, monkeypatch):
    from test_survival.stages import scope
    source, target, _ = experiments
    import_experiment(target, source, 'dev-results')
    write_json(target/'results/source-inventory.json', {
        'main': {'classes': {'p.A': {'path': 'src/main/java/A.java'}},
                 'methods': [{'class': 'p.A', 'method': 'f', 'signature': 'f()', 'line': 1, 'eligible': True}]},
        'test': {'classes': {'p.T': {'path': 'src/test/java/p/T.java'}}}})
    class Adapter:
        def __init__(self, *args):
            self.runner, self.helpers = self, target/'helpers'
        def ensure_anchor(self):
            pass
        def folder(self, index):
            return target
        def execute(self, command, cwd, log, timeout):
            log.write_text('class\tmethod\taccessor\np.A\tf\tfalse\n')
            return {'exit_code': 0}
        def setup_runner(self):
            pytest.fail('Imported coverage-scoped population was remeasured')
    monkeypatch.setattr(scope, 'JavaMavenAdapter', Adapter)
    monkeypatch.setattr(scope, 'select_scope', lambda survey, config: (survey, len(survey)))
    config = load(target)
    config['scope']['min_classes'] = 1
    scope.run(target, config)
    assert len(read_csv(target/'dev/dev-all-denominator.csv')) == 2
    assert [r['method'] for r in read_csv(target/'dev/dev-denominator.csv')] == ['two']


def test_import_survives_source_removal_and_changed_derived_execution(experiments):
    source, target, calls = experiments
    settings = yaml.safe_load((target/'experiment.yaml').read_text())
    settings['dev']['groups'][0].pop('derive_from')
    (target/'experiment.yaml').write_text(yaml.safe_dump(settings))
    import_experiment(target, source, 'dev-results')
    assert read_bytes(target/'results/raw/1-dev-scope.json') == read_bytes(source/'results/raw-derived/1-dev-scope.json')
    source.rename(source.with_name('archived-elsewhere'))
    for stage in (survive, cover):
        stage.run(target, load(target))
    assert all(call[2] in ('llm', 'local') for call in calls if len(call) == 3)
    assert read_json(target/'results/survival-consistency.json')['raw_count_matches']


def test_destination_build_failure_does_not_count_unused_imports_as_measured(experiments):
    source, target, _ = experiments
    write_json(target/'results/builds/3.json', {'sha': 'sha3', 'build': 'fail'})
    import_experiment(target, source, 'dev-results')
    survive.run(target, load(target))
    assert read_json(target/'results/survival-consistency.json')['raw_count_matches']
    assert read_csv(target/'results/survival.csv')[-1]['dev-all_alive'] == '2'
    cover.run(target, load(target))
    unavailable = read_json(target/'results/coverage-consistency.json')['missing']
    assert {r['group'] for r in unavailable if r['index'] == 3} == {'dev-all', 'dev-scope', 'local', 'llm'}


def test_missing_required_imported_coverage_fails_instead_of_silently_skipping(experiments):
    source, target, _ = experiments
    (source/'results/raw-coverage/3-dev-all.json').unlink()
    import_experiment(target, source, 'dev-results')
    survive.run(target, load(target))
    with pytest.raises(PipelineError, match='raw-coverage/3-dev-all.json'):
        cover.run(target, load(target))


def test_stale_source_denominator_cannot_overwrite_an_unmatched_group(experiments):
    source, target, _ = experiments
    settings = yaml.safe_load((source/'experiment.yaml').read_text())
    settings['dev']['groups'] = [g for g in settings['dev']['groups'] if g['name'] != 'local']
    (source/'experiment.yaml').write_text(yaml.safe_dump(settings))
    write_csv(source/'dev/local-denominator.csv', [], ['class', 'method', 'kind'])
    original = (target/'dev/local-denominator.csv').read_bytes()
    import_experiment(target, source, 'dev-results')
    assert (target/'dev/local-denominator.csv').read_bytes() == original


@pytest.mark.parametrize('section,keys,value', [
    ('runner', ('docker', 'image'), 'jdk:21'),
    ('runner', ('timeouts', 'test_class'), 60),
    ('runner', ('jvm', 'launcher'), '2g'),
    ('survival', ('flaky_rerun',), 0),
    ('survival', ('environment_errors', 'patterns'), ['java.net.BindException']),
    ('project', ('module',), 'other-module'),
    ('project', ('test_framework',), 'junit4'),
    ('dev', ('stable_runs',), 5),
    ('coverage', ('at_anchor',), False),
    ('coverage', ('changed_line',), False),
])
def test_result_affecting_settings_refuse_import_before_copy(experiments, section, keys, value):
    source, target, _ = experiments
    settings = yaml.safe_load((target/'experiment.yaml').read_text())
    parent = settings.setdefault(section, {})
    for key in keys[:-1]:
        parent = parent.setdefault(key, {})
    parent[keys[-1]] = value
    (target/'experiment.yaml').write_text(yaml.safe_dump(settings))
    with pytest.raises(PipelineError, match='result-affecting measurement settings'):
        import_experiment(target, source, 'dev-results')
    assert not (target/'results/raw').exists()
    assert not (target/'state/import.json').exists()


def test_operational_settings_and_obsolete_generation_options_allow_import(experiments):
    source, target, _ = experiments
    settings = yaml.safe_load((source/'experiment.yaml').read_text())
    settings['generators'] = [{'obsolete_generator': True, 'rounds': {'retry_on_zero_compile': 1}}]
    settings['survival'] = {'dev_cache': 'none'}
    settings['obsolete_report_option'] = True
    (source/'experiment.yaml').write_text(yaml.safe_dump(settings))
    target_settings = yaml.safe_load((target/'experiment.yaml').read_text())
    target_settings['runner'] = {'workers': {'survive': 1}, 'reuse': {'checkouts': '/cache'},
                                 'docker': {'mounts': {'/host': '/repo'}, 'env_file': '/private/docker.env'}}
    (target/'experiment.yaml').write_text(yaml.safe_dump(target_settings))
    import_experiment(target, source, 'dev-results')
    assert set(read_json(target/'state/import.json')['dev-results']['groups']) == {'dev-all', 'dev-scope'}


def test_unknown_archived_measurement_setting_is_not_silently_ignored(experiments):
    source, target, _ = experiments
    settings = yaml.safe_load((source/'experiment.yaml').read_text())
    settings['runner'] = {'unknown_measurement_option': 'unsafe-to-guess'}
    (source/'experiment.yaml').write_text(yaml.safe_dump(settings))
    with pytest.raises(PipelineError, match='source compatibility configuration'):
        import_experiment(target, source, 'dev-results')
    assert not (target/'results/raw').exists()


def test_import_hashes_copied_bytes_and_retains_identical_tree(experiments, monkeypatch):
    import test_survival.dev_results as module
    source, target, _ = experiments
    changed = 'results/raw/1-dev-all.json'
    tree_path = target/'dev/src-test-t/java/p/T.java'
    before = tree_path.stat()
    original_copy = module.shutil.copy2
    copies = []
    def copy(src, dst):
        copies.append(str(src))
        assert 'src-test-t' not in str(src)
        if src == source/changed:
            record = read_json(src)
            record['late_observation'] = True
            write_json(src, record)
        return original_copy(src, dst)
    monkeypatch.setattr(module.shutil, 'copy2', copy)
    import_experiment(target, source, 'dev-results')
    record = read_json(target/'state/import.json')['dev-results']
    assert record['files'][changed] == file_hash(target/changed)
    assert read_json(target/changed)['late_observation']
    after = tree_path.stat()
    assert (before.st_ino, before.st_mtime_ns, before.st_ctime_ns) == (after.st_ino, after.st_mtime_ns, after.st_ctime_ns)
    assert copies
    assert read_json(target/'state/prepare.json')['dev_baseline']['source'] == str(source)


def test_digest_cache_avoids_repeated_reads_and_detects_same_size_changes(tmp_path, monkeypatch):
    import os
    import test_survival.dev_results as module
    path = tmp_path/'result.json'
    path.write_text('AAAA')
    module._file_hash.cache_clear()
    original_read = Path.read_bytes
    reads = []
    def read(self):
        reads.append(self)
        return original_read(self)
    monkeypatch.setattr(Path, 'read_bytes', read)
    old = module.file_hash(path)
    stat = path.stat()
    assert module.file_hash(path) == old
    assert len(reads) == 1
    path.write_text('BBBB')
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert module.file_hash(path) != old  # ctime changed even with the old mtime.
    assert len(reads) == 2
    replacement = tmp_path/'replacement'
    replacement.write_text('CCCC')
    os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    replacement.replace(path)
    module.file_hash(path)
    assert len(reads) == 3


def test_repeated_validation_and_progress_use_cached_digests(experiments, monkeypatch):
    import test_survival.dev_results as module
    source, target, _ = experiments
    import_experiment(target, source, 'dev-results')
    module._file_hash.cache_clear()
    reads = []
    original_read = Path.read_bytes
    def read(self):
        reads.append(self)
        return original_read(self)
    monkeypatch.setattr(Path, 'read_bytes', read)
    provenance = module.load_provenance(target)
    groups = module.imported_groups(target, load(target), 'survive', provenance=provenance)
    initial_reads = len(reads)
    assert initial_reads > 0
    for _ in range(2):
        module.imported_groups(target, load(target), 'survive', provenance=provenance)
        for group in groups:
            folder = 'raw-derived' if group == 'dev-scope' else 'raw'
            relative = f'results/{folder}/1-{group}.json'
            module.imported_record(target, relative, provenance=provenance)
            assert module.imported_file_valid(target, relative, provenance['files'])
    assert len(reads) == initial_reads


def test_import_invalidates_scope_and_rebuilds_llm_subsampling_and_funnels(experiments, monkeypatch):
    from test_survival.config import STAGES, stage_hash
    source, target, _ = experiments
    settings = yaml.safe_load((target/'experiment.yaml').read_text())
    settings['population'] = {'matching': 'subsample-to-dev'}
    (target/'experiment.yaml').write_text(yaml.safe_dump(settings))
    config = load(target)
    for stage in STAGES:
        write_json(target/f'state/{stage}.json', {'status': 'completed', 'config_hash': stage_hash(config, stage)})
    write_csv(target/'dev/dev-denominator.csv', [], ['class', 'method', 'kind'])
    root = target/'generated/llm/round1'
    java = root/'sources/ZSL/L.java'
    java.parent.mkdir(parents=True)
    java.write_text('class L { @Test void one() { one(); } @Test void two() { two(); } }')
    write_json(root/'funnel.json', {'developer_denominator': 0, 'ratio_to_dev': None})
    import_experiment(target, source, 'dev-results')
    assert read_json(target/'state/prepare.json')['status'] == 'completed'
    assert all(read_json(target/f'state/{s}.json')['status'] == 'pending' for s in STAGES[1:])
    population.freeze(target, config)
    assert len(read_json(target/'results/frozen-denominators.json')['llm']) == 1
    funnel = read_json(root/'funnel.json')
    assert funnel['developer_denominator'] == 1 and funnel['ratio_to_dev'] == 2


def test_refuses_sources_measured_under_the_cumulative_rule(experiments):
    from test_survival.dev_results import imported_for
    source, target, calls = experiments
    curves = read_csv(source/'results/survival.csv')
    assert 'dev-all_broken' in curves[0]
    # A source written by the old tool: `<group>_lost` instead of the per-commit columns.
    old = [{k.replace('_broken', '_lost'):v for k,v in r.items() if not k.endswith(('_recovered', '_never_failed'))} for r in curves]
    write_csv(source/'results/survival.csv', old, list(old[0]))
    with pytest.raises(PipelineError, match='dev-(all|scope) in .*removed cumulative survival rule.*b1174d6'):
        import_experiment(target, source, 'dev-results')
    assert not (target/'state/import.json').exists()
    # Without survival.csv, a `dead` marker in a raw record identifies the old rule.
    (source/'results/survival.csv').unlink()
    path = source/'results/raw/3-dev-all.json'; raw = read_json(path); original = deepcopy(raw)
    raw['methods'][0].update(state='dead', message='not executed; failed at index 1'); write_json(path, raw)
    with pytest.raises(PipelineError, match='removed cumulative survival rule'):
        import_experiment(target, source, 'dev-results')
    write_json(path, original); write_csv(source/'results/survival.csv', curves, list(curves[0]))
    import_experiment(target, source, 'dev-results')
    state = read_json(target/'state/import.json')
    assert state['dev-results']['survival_rule'] == 'per-commit'
    # An import recorded by the old tool is refused where its per-commit records would be read.
    del state['dev-results']['survival_rule']; write_json(target/'state/import.json', state)
    from test_survival.dev_results import imported_groups
    assert imported_groups(target, load(target)).keys() == {'dev-all', 'dev-scope'}
    for stage in ('survive', 'cover'):
        with pytest.raises(PipelineError, match='removed cumulative survival rule.*b1174d6'):
            imported_for(target, load(target), stage)


def test_refuses_coverage_that_is_older_than_the_survival_results(experiments):
    """Survival measured again leaves the earlier coverage in place until cover runs."""
    source, target, calls = experiments
    files = lambda: sorted(p for p in target.rglob('*') if p.is_file() and p.name != 'run.lock')
    before = files()
    write_json(source/'state/cover.json', dict(status='pending', notes='Invalidated by survive'))
    with pytest.raises(PipelineError, match='coverage of dev-(all|scope) in .* is not current for its survival results'):
        import_experiment(target, source, 'dev-results')
    (source/'state/cover.json').unlink()
    # Coverage of the cumulative rule held only the methods that had not failed yet.
    path = source/'results/raw-coverage/3-dev-all.json'; raw = read_json(path); original = deepcopy(raw)
    raw['methods'] = raw['methods'][:1]; write_json(path, raw)
    with pytest.raises(PipelineError, match='coverage of dev-all in .* was not measured on every method .*raw-coverage/3-dev-all.json'):
        import_experiment(target, source, 'dev-results')
    assert files() == before  # refused before anything was copied
    write_json(path, original); write_json(source/'state/cover.json', dict(status='completed'))
    import_experiment(target, source, 'dev-results')
    assert read_json(target/'state/import.json')['dev-results']['survival_rule'] == 'per-commit'


def test_refuses_coverage_that_counts_methods_not_passing_at_t(experiments):
    """A group's coverage is of its methods passing at t. A source aggregated while
    every frozen method counted is refused when one of them does not pass at t."""
    from test_survival.dev_results import imported_for
    source, target, calls = experiments
    files = lambda: sorted(p for p in target.rglob('*') if p.is_file() and p.name != 'run.lock')
    before = files()
    assert read_json(source/'results/passing-at-t.json')['dev-all'] == [m['id'] for m in read_json(source/'results/frozen-denominators.json')['dev-all']]
    for folder, group in (('raw', 'dev-all'), ('raw-derived', 'dev-scope')):
        path = source/f'results/{folder}/0-{group}.json'; raw = read_json(path)
        for m in raw['methods']:
            if m['method'] == 'two': m['state'] = 'fail'
        write_json(path, raw)
    # Written by the earlier tool: no record of the methods passing at t.
    (source/'results/passing-at-t.json').unlink()
    with pytest.raises(PipelineError, match='coverage of dev-(all|scope) in .* counts methods that do not pass at t'):
        import_experiment(target, source, 'dev-results')
    assert files() == before  # refused before anything was copied
    # Aggregated and covered again by this tool, the source is its methods passing at t.
    survive.aggregate(source, load(source)); cover.run(source, load(source))
    assert read_json(source/'results/passing-at-t.json') == {'dev-all': [m['id'] for m in read_json(source/'results/frozen-denominators.json')['dev-all'][:1]],
                                                             'dev-scope': [], 'local': read_json(source/'results/passing-at-t.json')['local'], 'llm': []}
    assert [m['method'] for m in read_json(source/'results/raw-coverage/3-dev-all.json')['methods']] == ['one']
    import_experiment(target, source, 'dev-results')
    state = read_json(target/'state/import.json')
    assert state['dev-results']['followed_rule'] == 'passing-at-t'
    # An import recorded before the rule is refused where its coverage would be read.
    write_json(target/'results/passing-at-t.json', read_json(source/'results/passing-at-t.json'))
    assert imported_for(target, load(target), 'cover')
    del state['dev-results']['followed_rule']; write_json(target/'state/import.json', state)
    with pytest.raises(PipelineError, match='imported coverage of dev-(all|scope) counts methods that do not pass at t'):
        imported_for(target, load(target), 'cover')
    assert imported_for(target, load(target), 'survive')


def test_batch_line_maps_of_the_cumulative_rule_are_refused_without_other_signs(tmp_path):
    """No survival.csv, every method present and passing: only the line map shows the rule."""
    from test_survival.dev_results import check_source_rule
    methods = [dict(id='p.T#one', state='pass')]
    write_json(tmp_path/'results/raw/1-dev.json', dict(status='evaluated', methods=methods))
    write_json(tmp_path/'results/raw-coverage/1-dev.json', dict(status='evaluated', methods=methods))
    relatives = ['results/raw/1-dev.json', 'results/raw-coverage/1-dev.json', 'results/coverage/1-dev-lines.csv']
    plan = {r: tmp_path/r for r in relatives}
    row = dict(file='src/main/java/A.java', line=1, covered='yes')
    write_csv(tmp_path/relatives[2], [row], list(row), compress=True)
    check_source_rule(tmp_path, 'dev', relatives, plan, {'p.T#one'})  # legacy maps never had the column
    with pytest.raises(PipelineError, match='removed cumulative survival rule.*1-dev-lines.csv has no covered_passing column'):
        check_source_rule(tmp_path, 'dev', relatives, plan, {'p.T#one'}, batch=True)
    write_csv(tmp_path/relatives[2], [], ['file', 'line', 'covered', 'covered_passing'], compress=True)  # a map without rows
    check_source_rule(tmp_path, 'dev', relatives, plan, {'p.T#one'}, batch=True)


def test_records_beyond_the_last_commit_are_neither_checked_nor_copied(experiments):
    """A range that was shortened leaves records the source can no longer measure again."""
    source, target, calls = experiments
    stale = read_json(source/'results/raw-coverage/3-dev-all.json'); stale['methods'] = stale['methods'][:1]
    write_json(source/'results/raw-coverage/4-dev-all.json', stale)
    old = read_json(source/'results/raw/3-dev-all.json'); old['methods'][0]['state'] = 'dead'
    write_json(source/'results/raw/4-dev-all.json', old)
    (source/'results/coverage/4-dev-all-lines.csv').write_text('file,line,covered\n')
    import_experiment(target, source, 'dev-results')
    files = read_json(target/'state/import.json')['dev-results']['files']
    assert 'results/raw-coverage/3-dev-all.json' in files and not [f for f in files if '/4-dev-all' in f]
    assert not list((target/'results').rglob('4-dev-all*'))


def test_cover_runner_lifecycle_uses_submitted_jobs_even_with_extra_frozen_group(experiments):
    import shutil
    source, target, calls = experiments
    settings = yaml.safe_load((target/'experiment.yaml').read_text())
    settings['generators'] = []
    settings['dev']['groups'] = [g for g in settings['dev']['groups'] if g['name'] != 'local']
    (target/'experiment.yaml').write_text(yaml.safe_dump(settings))
    frozen = read_json(target/'results/frozen-denominators.json')
    frozen.pop('local')
    write_json(target/'results/frozen-denominators.json', frozen)
    import_experiment(target, source, 'dev-results')
    shutil.copy2(source/'results/survival.csv', target/'results/survival.csv')
    write_json(target/'results/passing-at-t.json', {g: [t['id'] for t in rows] for g, rows in frozen.items()})
    cover.run(target, load(target))
    assert calls[0] == ('setup',)
    assert [(phase, group) for phase, _, group in calls[1:]] == [('B', 'llm')]*3


def test_cover_does_not_start_runner_when_no_measurement_jobs_exist(experiments):
    import shutil
    source, target, calls = experiments
    settings = yaml.safe_load((target/'experiment.yaml').read_text())
    settings['coverage'] = {'at_anchor': False, 'changed_line': False}
    (target/'experiment.yaml').write_text(yaml.safe_dump(settings))
    for index in (1, 3):
        write_json(target/f'results/builds/{index}.json', {'build': 'fail'})
    for name in ('survival.csv', 'passing-at-t.json'):
        shutil.copy2(source/'results'/name, target/'results'/name)
    cover.run(target, load(target))
    assert calls == []


def test_imported_baseline_validation_preserves_source_stability_set(experiments):
    from test_survival.dev_results import imported_baseline
    source, target, _ = experiments
    import_experiment(target, source, 'dev-results')
    assert imported_baseline(target, load(target))
    write_csv(target/'dev/dev-methods-all.csv', [], ['class', 'method', 'stable'])
    with pytest.raises(PipelineError, match='dev-methods-all.csv'):
        imported_baseline(target, load(target))


def set_unmapped_policy(exp, policy):
    config = yaml.safe_load((exp/'experiment.yaml').read_text())
    config['dev']['unmapped'] = policy
    (exp/'experiment.yaml').write_text(yaml.safe_dump(config))


def write_unmapped_audit(exp, count=1):
    from test_survival.dev_results import UNMAPPED_AUDIT
    write_csv(exp/UNMAPPED_AUDIT,
              [{'class': 'Outer$Nested', 'name': f'inherited{i}()', 'runs_seen': 3,
                'reason': 'no-source-method'} for i in range(count)],
              ['class', 'name', 'runs_seen', 'reason'])


@pytest.fixture
def prepare_import(monkeypatch):
    from test_survival.stages import prepare
    class Adapter:
        def __init__(self, *args): pass
        def git(self, *args):
            if args[0] == 'rev-parse': return 'anchor' if args[1] == 't^{commit}' else 'sha3'
            if args[0] == 'rev-list':
                return 'sha1\nsha2\nsha3' if '--reverse' in args else 'sha3\nsha2\nsha1\nanchor'
            if args[0] == 'diff': return 'src/main/java/A.java'
            if args[0] == 'show': return '2026-01-01\nchange' if '%n' in args[2] else '2026-01-01'
            raise AssertionError(args)
        def build(self, *args): return {'build': 'ok'}
        def setup_runner(self): pass
        def baseline(self): raise AssertionError('Imported baseline must be reused')
    monkeypatch.setattr(prepare, 'JavaMavenAdapter', Adapter)
    monkeypatch.setattr(prepare, 'log', lambda *args: None)
    return prepare.run


@pytest.mark.parametrize('selection', ['dev-baseline', 'dev-results'])
@pytest.mark.parametrize('source_count', [None, 0, 1])
def test_import_preserves_unmapped_audit_and_refreshes_disclosures(experiments, prepare_import, selection, source_count):
    from test_survival.config import STAGES, canonical_hash
    from test_survival.dev_results import UNMAPPED_AUDIT
    from test_survival.rules.dev_denominator import unmapped_note
    source, target, _ = experiments
    for exp in (source, target):
        set_unmapped_policy(exp, 'exclude')
    if source_count is not None:
        write_unmapped_audit(source, source_count)
    write_unmapped_audit(target, 2)
    anchor = read_json(target/'results/anchor.json')
    anchor.update(dev_unmapped_excluded=2, deviations=['unrelated deviation', unmapped_note(2)])
    write_json(target/'results/anchor.json', anchor)
    for stage in STAGES:
        write_json(target/f'state/{stage}.json', {'status': 'completed'})
    source_before = {str(p.relative_to(source)): file_hash(p) for p in source.rglob('*') if p.is_file()}
    import_experiment(target, source, selection)
    provenance = read_json(target/'state/import.json')[selection]
    assert provenance['source_sha256'] == canonical_hash(provenance['files'])
    if source_count is None:
        assert not (target/UNMAPPED_AUDIT).exists()
        assert UNMAPPED_AUDIT not in provenance['files']
    else:
        assert provenance['files'][UNMAPPED_AUDIT] == file_hash(source/UNMAPPED_AUDIT) == file_hash(target/UNMAPPED_AUDIT)
        if selection == 'dev-results':
            assert provenance['source_files'][UNMAPPED_AUDIT] == UNMAPPED_AUDIT
    assert read_json(target/'state/prepare.json')['status'] == 'completed'
    assert all(read_json(target/f'state/{stage}.json')['status'] == 'pending' for stage in STAGES[1:])
    anchor = read_json(target/'results/anchor.json')
    assert anchor['dev_unmapped_excluded'] == (source_count or 0)
    assert anchor['deviations'] == ['unrelated deviation'] + ([unmapped_note(1)] if source_count else [])
    # A normal resume can skip prepare; funnels must already see the new count.
    _, funnel = population.count_round(target, load(target), load(target)['generators'][0], target/'generated/llm/round1')
    assert funnel['dev_unmapped_excluded'] == (source_count or 0)
    assert funnel['notes'] == ([unmapped_note(1)] if source_count else [])
    # Explicit preparation must preserve the imported count without rerunning tests.
    prepare_import(target, load(target))
    assert read_json(target/'results/anchor.json')['dev_unmapped_excluded'] == (source_count or 0)
    assert source_before == {str(p.relative_to(source)): file_hash(p) for p in source.rglob('*') if p.is_file()}


@pytest.mark.parametrize('selection', ['dev-baseline', 'dev-results'])
@pytest.mark.parametrize('change', ['edit', 'delete', 'inject'])
def test_prepare_rejects_changed_imported_unmapped_audit(experiments, prepare_import, selection, change):
    from test_survival.dev_results import UNMAPPED_AUDIT, imported_groups
    source, target, _ = experiments
    for exp in (source, target):
        set_unmapped_policy(exp, 'exclude')
    if change != 'inject':
        write_unmapped_audit(source)
    import_experiment(target, source, selection)
    if change in ('edit', 'inject'):
        write_unmapped_audit(target, 2)
    else:
        (target/UNMAPPED_AUDIT).unlink()
    message = 'unrecorded exclusion audit' if change == 'inject' else 'dev-unmapped-excluded.csv'
    if selection == 'dev-results':
        with pytest.raises(PipelineError, match=message):
            imported_groups(target, load(target))
    with pytest.raises(PipelineError, match=message):
        prepare_import(target, load(target))


@pytest.mark.parametrize('source_policy,target_policy', [('error', 'exclude'), ('exclude', 'error')])
def test_dev_results_refuses_unmapped_policy_mismatch_before_copy(experiments, source_policy, target_policy):
    source, target, _ = experiments
    set_unmapped_policy(source, source_policy)
    set_unmapped_policy(target, target_policy)
    before = {str(p.relative_to(target)): p.read_bytes() for p in target.rglob('*') if p.is_file()}
    with pytest.raises(PipelineError, match='measurement settings.*unmapped'):
        import_experiment(target, source, 'dev-results')
    assert all((target/path).read_bytes() == data for path, data in before.items())
    assert not (target/'state/import.json').exists()


@pytest.mark.parametrize('policy', ['error', 'exclude'])
def test_dev_results_revalidates_unmapped_policy_after_import(experiments, prepare_import, policy):
    from test_survival.dev_results import imported_baseline, imported_groups
    source, target, _ = experiments
    for exp in (source, target):
        set_unmapped_policy(exp, policy)
    import_experiment(target, source, 'dev-results')
    set_unmapped_policy(target, 'error' if policy == 'exclude' else 'exclude')
    for check in (imported_baseline, imported_groups, prepare_import):
        with pytest.raises(PipelineError, match='unmapped'):
            check(target, load(target))


def test_legacy_dev_results_manifest_defaults_to_error_without_mutation(experiments):
    from test_survival.dev_results import imported_baseline, imported_groups
    source, target, _ = experiments
    import_experiment(target, source, 'dev-results')
    manifest = read_json(target/'state/import.json')
    del manifest['dev-results']['compatibility']['measurement_settings']['unmapped']
    write_json(target/'state/import.json', manifest)
    before = (target/'state/import.json').read_bytes()
    assert imported_baseline(target, load(target))
    assert imported_groups(target, load(target))
    assert (target/'state/import.json').read_bytes() == before
    set_unmapped_policy(target, 'exclude')
    with pytest.raises(PipelineError, match='unmapped'):
        imported_baseline(target, load(target))


@pytest.mark.parametrize('when', ['before', 'after-legacy', 'reimport'])
def test_selection_only_parent_preserves_imported_child_routing(experiments, when, monkeypatch):
    from test_survival.dev_results import imported_groups
    from test_survival.progress import snapshot
    from test_survival.report.consistency import build
    source, target, calls = experiments
    if when != 'before':
        import_experiment(target, source, 'dev-results')
    settings = yaml.safe_load((target/'experiment.yaml').read_text())
    next(g for g in settings['dev']['groups'] if g['name']=='dev-all')['frozen'] = False
    (target/'experiment.yaml').write_text(yaml.safe_dump(settings))
    if when != 'after-legacy':
        import_experiment(target, source, 'dev-results')
    else:
        # Pre-fix import manifests have no explicit folder hint.
        state = read_json(target/'state/import.json')
        for group in state['dev-results']['groups'].values():
            group.pop('raw_folder', None)
        write_json(target/'state/import.json', state)
    provenance = read_json(target/'state/import.json')['dev-results']
    before = {p:read_bytes(target/p) for p in provenance['files']}
    folder = 'raw-derived' if when=='after-legacy' else 'raw'
    assert survive.raw_folder('dev-scope',load(target),provenance)==folder
    source.rename(source.with_name('archived'))
    assert 'dev-all' in imported_groups(target,load(target))  # Still available for selection.
    for stage in (survive,cover):
        stage.run(target,load(target))
    assert before == {p:read_bytes(target/p) for p in before}
    assert {c[2] for c in calls if len(c)==3} == {'local','llm'}
    assert read_json(target/f'results/{folder}/2-dev-scope.json')['status']=='skipped-untouched'
    assert read_json(target/'results/survival-consistency.json')['raw_count_matches']
    assert 'dev-all_alive' not in read_csv(target/'results/survival.csv')[0]
    from test_survival.adapters.java_maven import JavaMavenAdapter
    monkeypatch.setattr(JavaMavenAdapter,'provenance',lambda _: 'archived-runner')
    monkeypatch.setattr(JavaMavenAdapter,'run_fingerprints',lambda *a: ('archived-fingerprint',))
    assert snapshot(target,'survive',load(target))['done']==4  # index 0 and three commits
    summary=build(target,load(target))
    assert summary['imported_dev_results']['groups']==['dev-scope']
    assert summary['final_survivors']['dev-scope']==0


def test_selection_only_import_is_filtered_when_child_is_local(experiments):
    from test_survival.dev_results import imported_for, imported_groups
    source,target,calls=experiments
    import_experiment(target,source,'dev-results')
    state=read_json(target/'state/import.json')
    del state['dev-results']['groups']['dev-scope']
    write_json(target/'state/import.json',state)
    settings=yaml.safe_load((target/'experiment.yaml').read_text())
    next(g for g in settings['dev']['groups'] if g['name']=='dev-all')['frozen']=False
    (target/'experiment.yaml').write_text(yaml.safe_dump(settings))
    config=load(target)
    # Unused measurement evidence must not even be validated. Scope imports
    # remain available from the common developer baseline and frozen selection.
    (target/'results/raw-coverage/0-dev-all.json').unlink()
    assert 'dev-all' in imported_groups(target,config)
    assert imported_for(target,config,'cover')[1]=={}
    for stage in (survive,cover):stage.run(target,config)
    assert {c[2] for c in calls if len(c)==3}=={'dev-scope','local','llm'}
    assert 'dev-all_alive' not in read_csv(target/'results/survival.csv')[0]
    assert 'scope_dev-all_covered' not in read_csv(target/'results/changed-lines.csv')[0]
