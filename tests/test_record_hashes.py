from copy import deepcopy
import hashlib

import pytest

from test_survival.adapters.java_maven import JavaMavenAdapter
from test_survival.config import as_written, canonical_hash, validate
from test_survival.io import write_json


@pytest.mark.parametrize('production,expected', [
    (False, 'ec2c464726b103f73da5fe8d8e5d62a60e0419a9dd2bfd8877b2446fab3fdbaa'),
    (True, 'b22a9dfa56fad480fbb7b6380b6cd5e50813ba78401ccb8bac99285056814981'),
])
def test_parallel_workers_preserve_base_provenance(tmp_path, production, expected):
    # Canonical hashes of the complete mappings reported by main at 76b4cc7,
    # which main still reported at 011f86e. Batch measurements then began to
    # compile generated files alone and to restore system properties between
    # groups: the files that do so differ, and nothing else does.
    from test_survival.adapters.run_reuse import PRE_FILE_UNITS
    config = validate(dict(name='resume', project={'repo': '/unused'}, anchor='t'))
    actual = JavaMavenAdapter(tmp_path, config).provenance(production_coverage=production)
    assert canonical_hash({**actual, **PRE_FILE_UNITS}) == expected
    assert all(actual[name] != digest for name, digest in PRE_FILE_UNITS.items())


def test_screening_records_survive_the_file_unit_change_and_measurements_do_not(tmp_path):
    from test_survival.adapters.run_reuse import PRE_FILE_UNITS, survival_provenance_matches
    config = validate(dict(name='resume', project={'repo': '/unused'}, anchor='t'))
    adapter = JavaMavenAdapter(tmp_path, config)
    source = tmp_path/'T.java'; source.write_text('class T {}')
    before = {**adapter.provenance(), **PRE_FILE_UNITS}
    keys = adapter.screen_fingerprints(source, 1)
    assert keys[0] == adapter.screen_fingerprint(source, 1)
    assert adapter.screen_fingerprint(source, 1, provenance=before) in keys[1:]
    assert not survival_provenance_matches(before, adapter.provenance())


def test_helper_jvm_options_keep_every_record_key(tmp_path):
    # snapshot_compile.py as main had it at 4bd93e4. Its helper JVMs then got
    # startup options of their own: javac compiles the same sources with the
    # same options, so records keyed by that revision stay valid as they are.
    from pathlib import Path
    import test_survival.adapters.snapshot_compile as module
    config = validate(dict(name='resume', project={'repo': '/unused'}, anchor='t'))
    for production in (False, True):
        reported = JavaMavenAdapter(tmp_path, config).provenance(production_coverage=production)['snapshot_compile.py']
        assert reported == 'c9f95c28d99e5d097f9aa84e81527ce702c6a31f17664a8c309869d6c819452b'
    assert hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest() != reported


def test_first_tier_test_jvms_keep_every_record_key(tmp_path):
    # policy_coverage.py as main had it at 3728cb1. Its test JVMs then started
    # on the first JIT tier: they run the same classes under the same agent, so
    # verdicts and covered lines, and the records keyed by them, stay valid.
    from pathlib import Path
    import test_survival.adapters.policy_coverage as module
    config = validate(dict(name='resume', project={'repo': '/unused'}, anchor='t'))
    for production in (False, True):
        reported = JavaMavenAdapter(tmp_path, config).provenance(production_coverage=production)['policy_coverage.py']
        assert reported == 'dc18c7933b29320af06986064bd14169ee533b4587570da30c3673ecd75cacc0'
    assert hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest() != reported


def test_alone_retries_of_failed_chunks_keep_every_record_key(tmp_path):
    # policy_coverage.py as main had it at e6a2fb7. A failed survival chunk then
    # began to run each of its groups again alone before falling back: a batch
    # without a failed chunk is written as before, and a lineless row of a lost
    # group is measured again under any key, so records keyed by it stay valid.
    from pathlib import Path
    import test_survival.adapters.policy_coverage as module
    from test_survival.adapters.run_reuse import frozen_tree_fingerprint
    current = hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
    previous = '5fee7820bc5649f05d004cd31c3487a9bf24065ba48b59be3d9d493e46e1a89b'
    assert current != previous
    assert frozen_tree_fingerprint(current) == frozen_tree_fingerprint(previous)


def test_unreadable_screening_reports_keep_every_record_key(tmp_path):
    # java_worker.py as main had it at bd24252. Screening then began to record
    # the methods of a file whose run left an unreadable launcher report as
    # errors instead of failing the worker: no record that revision wrote is
    # written differently, so records keyed by it stay valid as they are.
    from pathlib import Path
    import test_survival.adapters.java_worker as module
    config = validate(dict(name='resume', project={'repo': '/unused'}, anchor='t'))
    for production in (False, True):
        reported = JavaMavenAdapter(tmp_path, config).provenance(production_coverage=production)['java_worker.py']
        assert reported == '96433cbd857e790347e819fc482296a44002652bebb313f0a07f73a68d658fdc'
    assert hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest() != reported


def test_default_jit_profile_keeps_every_record_key(tmp_path, monkeypatch):
    # java_maven.py and stages/batch.py as main had them at 3728cb1. They then
    # learned SURVIVAL_JVM_TEST_TIERS: unset, they launch and key every batch as
    # before, so records published by that revision stay valid as they are.
    from pathlib import Path
    import test_survival.adapters.java_maven as adapter
    import test_survival.stages.batch as batch
    from test_survival.adapters.run_reuse import frozen_tree_fingerprint, scope_compatible_fingerprint
    from test_survival.config import ConfigError, test_jvm_tiers
    config = validate(dict(name='resume', project={'repo': '/unused'}, anchor='t'))
    def keys():
        return (JavaMavenAdapter(tmp_path, config).provenance(), JavaMavenAdapter(tmp_path, config).provenance(production_coverage=True),
                frozen_tree_fingerprint(hashlib.sha256(Path(batch.__file__).read_bytes()).hexdigest()))
    monkeypatch.delenv('SURVIVAL_JVM_TEST_TIERS', raising=False)
    scope, production, implementation = keys()
    assert production['java_maven.py'] == '28f4a4ad6145ec377513bf2cb128263d71e918bd40065daba3433842d22d792d'
    assert scope['java_maven.py'] == scope_compatible_fingerprint(production['java_maven.py'])
    assert implementation == 'a29009b0b79370f87bab08fc6b9938f4557d18372c4e3fe3456c14aa0de8dd39'
    assert hashlib.sha256(Path(adapter.__file__).read_bytes()).hexdigest() != production['java_maven.py']
    assert hashlib.sha256(Path(batch.__file__).read_bytes()).hexdigest() != implementation
    # The profile is no part of the tool's provenance: screening and build
    # records, which no batch JVM wrote, are shared by both profiles. Batch rows
    # are told apart by their own key (tests/test_batch_baseline.py).
    monkeypatch.setenv('SURVIVAL_JVM_TEST_TIERS', 'first')
    assert keys() == (scope, production, implementation)
    assert test_jvm_tiers() == 'first' and test_jvm_tiers({}) == test_jvm_tiers({'SURVIVAL_JVM_TEST_TIERS': ''}) == 'default'
    for value in ('1', 'First', 'c1', 'none'):
        with pytest.raises(ConfigError, match='SURVIVAL_JVM_TEST_TIERS: allowed values: default, first'):
            test_jvm_tiers({'SURVIVAL_JVM_TEST_TIERS': value})


def test_operational_changes_reuse_build_run_and_method_coverage(tmp_path, monkeypatch):
    config = validate(dict(name='resume', project={'repo': '/unused'}, anchor='t'))
    method = {'file': 'T.java', 'class': 'T', 'method': 'test', 'id': 'one'}
    (tmp_path/'T.java').write_text('class T {}')
    write_json(tmp_path/'results/anchor.json', {'sha': 'anchor'})
    initial = JavaMavenAdapter(tmp_path, config)
    (initial.folder(0)/'target/classes').mkdir(parents=True)
    write_json(tmp_path/'results/builds/0.json', {'sha': 'anchor', 'build': 'ok', 'input_sha256': initial.build_fingerprint('anchor')})
    calls = []
    def worker(self, job):
        calls.append(job)
        result = {'sha': job['sha'], 'input_sha256': job['input_sha256'], 'runner_sha256': job['runner_sha256']}
        write_json(self.exp/job['output'], result)
        if job.get('coverage_xml'):
            path = self.exp/job['coverage_xml']
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('<coverage/>')
        return result
    monkeypatch.setattr(JavaMavenAdapter, 'worker', worker)
    initial.run_group(0, 'dev', [method])
    initial.method_coverage(method)
    assert len(calls) == 2
    changed = deepcopy(config)
    changed['runner']['workers'].update(build=1, survive=2, cover=3)
    changed['runner']['reuse'].update(checkouts='/other/checkouts', classpath_cache='/other/classpath')
    changed['runner']['docker'].update(mounts={'/different': '/repo'}, env_file='/private/docker.env')
    changed['model']['env_file'] = '/private/model.env'
    resumed = JavaMavenAdapter(tmp_path, changed)
    assert resumed.build_fingerprint('anchor') == initial.build_fingerprint('anchor')
    assert resumed.run_fingerprint([method]) == initial.run_fingerprint([method])
    resumed.build(0, 'anchor')
    resumed.run_group(0, 'dev', [method])
    resumed.method_coverage(method)
    assert len(calls) == 2
    changed['runner']['timeouts']['test_class'] += 1
    assert JavaMavenAdapter(tmp_path, changed).build_fingerprint('anchor') != initial.build_fingerprint('anchor')
    JavaMavenAdapter(tmp_path, changed).run_group(0, 'dev', [method])
    JavaMavenAdapter(tmp_path, changed).method_coverage(method)
    assert len(calls) == 4


def test_records_keyed_before_the_operational_hash_policy_are_reused(tmp_path, monkeypatch):
    config = validate(dict(name='resume', project={'repo': '/unused'}, anchor='t',
                           runner={'workers': {'build': 2}, 'reuse': {'checkouts': '/old/checkouts'},
                                   'docker': {'mounts': {'/host/repo': '/repo'}, 'env_file': '/private/docker.env'}}))
    method = {'file': 'T.java', 'class': 'T', 'method': 'test', 'id': 'one'}
    (tmp_path/'T.java').write_text('class T {}')
    write_json(tmp_path/'results/anchor.json', {'sha': 'anchor'})
    adapter = JavaMavenAdapter(tmp_path, config)
    provenance = adapter.provenance()
    # Keys exactly as main computed them before this policy: the full runner, operational settings included.
    legacy_runner = as_written(config['runner'], include_defaults=True)
    legacy_runner['docker'].pop('m2_volume')
    source = hashlib.sha256(b'class T {}').hexdigest()
    build_key = canonical_hash({'sha': 'anchor', 'runner': legacy_runner, 'module': '.'})
    run_key = canonical_hash({'methods': [('one', source)], 'project': config['project'], 'survival': {k:v for k,v in config['survival'].items() if k not in ('execution', 'selection')},
                              'runner': config['runner'], 'repeats': 1})
    coverage_key = canonical_hash({'method': method, 'source': source, 'project': config['project'], 'runner': config['runner'],
                                   'environment_errors': config['survival']['environment_errors']})
    assert build_key != adapter.build_fingerprint('anchor') and run_key != adapter.run_fingerprint([method])
    (adapter.folder(0)/'target/classes').mkdir(parents=True)
    write_json(tmp_path/'results/builds/0.json', {'sha': 'anchor', 'build': 'ok', 'input_sha256': build_key})
    write_json(tmp_path/'results/raw/0-dev.json', {'sha': 'anchor', 'input_sha256': run_key, 'runner_sha256': provenance})
    write_json(tmp_path/'results/dev-method-coverage-t/T#test.json', {'sha': 'anchor', 'input_sha256': coverage_key, 'runner_sha256': provenance})
    (tmp_path/'results/dev-method-coverage-t/T#test.xml').write_text('<coverage/>')
    monkeypatch.setattr(JavaMavenAdapter, 'worker', lambda self, job: pytest.fail('legacy-keyed record was remeasured'))
    assert adapter.build(0, 'anchor')['input_sha256'] == build_key
    assert adapter.run_group(0, 'dev', [method])['input_sha256'] == run_key
    assert adapter.method_coverage(method)['input_sha256'] == coverage_key
