"""Compatibility for measured survival records preceding execution-only changes."""
from ..io import read_json

# Historical runner provenances whose measured records stay valid. Each map
# lists EVERY file that differs from the current provenance for that era, so a
# record matches only when all other components are identical.
#
# PR #21 (0871fbb): launch orchestration and dead-method bookkeeping only.
PRE_BOUNDED_COVERAGE = {
    'java_maven.py': '56444d206dc46558a90e59e88ed948589b15ceccb85e240a808620e59a1844e1',
    'java_worker.py': '28f110f37c458d7b371a1e8ec139a4aacd088c57f56c8b4209d5e0560727cec5',
    'policy_coverage.py': '55641f372e3d7840830563d58b3d01373d809621a3ea4fb1ec948d329e3e3d2b',
    'PerTestCoverage.java': '38f5b9f652d094df030322549fda9f40a3dad1f388086f3f24b1ac4676049c83',
}
# PR #24 (2214f25): before the multi-release class-root fix. The JaCoCo report
# and PerTestCoverage analyzed target/classes as one root; records that
# succeeded had no META-INF/versions copies and are unchanged by the fix.
# Failed ones (coverage-fail) are never reused (see run_group).
PRE_MULTI_RELEASE = {
    'java_maven.py': 'c29403019713665135326de9d7c567c56ae494568542429445da0e04d55d8980',
    'java_worker.py': '18050d4c02aae2db2df912ee8ee7e685abb27f511467a9e658855092635df103',
    'PerTestCoverage.java': '38f5b9f652d094df030322549fda9f40a3dad1f388086f3f24b1ac4676049c83',
}
# Before the explicit System.exit at the end of PerTestCoverage.main: the helper only
# changed how the JVM terminates, never what it measured or wrote.
PRE_EXPLICIT_EXIT = {
    'PerTestCoverage.java': '77534f14a4fd91b9127470c258efe951be8de985d595bbb27d5b84e558fb636b',
}
# Main 846e056, before submodule commands moved to the reactor root. A root
# module (project.module: .) runs the same Maven commands with the same cache keys.
# Submodule provenances carry `reactor_module`, which no record from this era has,
# so this era never matches them.
PRE_REACTOR = {
    'java_maven.py': '23cfe6cfe3c0cc135ef236ca8796fd9568a460718e9a4d90e2c8f46b894e1e55',
    'java_worker.py': '3a8bef2cf3c2bccc09cf261f0bad7f963eab878725eb9cae213e59d82c79dbcd',
    'maven_dependencies.py': '895d95439e2c27937e14c3d78aa954570f5d5ad515de3a5859b0f53c4a3fa8dd',
    'cache.py': '9332cd7d9a8fcac8e8dd8df2572efe81c8784b3e45d5d9f0646912f498ed8147',
    'selection_context.py': 'ad251e59aeb38b02918bba70c05e46ae9b40ef32fad04c84f9456de996b76774',
}
HISTORICAL = (PRE_BOUNDED_COVERAGE, PRE_MULTI_RELEASE, PRE_EXPLICIT_EXIT, PRE_REACTOR)
# Main 011f86e, before batch measurements compiled every generated file alone and
# restored the launch-time system properties before each group. Screening always
# compiled one file per javac and one file per JVM, so its records stay valid.
# Batch measurements changed: no measurement key admits this era.
PRE_FILE_UNITS = {
    'PerTestCoverage.java': '848bb6d2402f2656a55537ed274e6fd5a733440b0e59a73023d200a60df1bd4f',
    'policy_coverage.py': 'fa05a373e8f93798d2884f924b883dcf667ddcca6a1274c7606e483f29d7004d',
    'snapshot_compile.py': '2622346816dd283a384944a76b5a4f4aadcff7f7480253de0fa32a552aa5ebf3',
    'dependencies.py': '36b044c0989f75ebea73f00cc87767322211cd6d5a70f5cd0f4670087122f4da',
    'java_worker.py': '6d79a1f3858e6c19dcab5c853a31b0f26a191d7bb465536e1b5b53d114555167',
}
# Main fa45856, before every non-java folder of the frozen src/test tree went into
# test runtimes. A tree whose only data folders are resources and suite stages and
# switches exactly the same files, so its records stay valid. A tree with other data
# folders carries `test_data_dirs` in its provenance, which no record from this era
# has, so this era never matches it. It combines with every era above: those list
# their differences from this layout.
PRE_TEST_DATA = {
    'java_maven.py': 'a8139c2f2e99a30f93071da240d5a07730016678599e37997d83ac6d37faa881',
    'java_worker.py': '4eb9e24ed984fd4dce0428cbaec32342163cefc5b2742a832e5c3a141e3d07dd',
    'policy_coverage.py': 'c7f5c2d9eee38f0d8e91dafc6e98a393895a55c1aa022d88e7415b54f92aac31',
    'PerTestCoverage.java': '5b659955ca802ce67026c091155df1f634ee8815cdb69a291cc40442e42fda2e',
}


def test_data_layouts(current):
    """The current provenance, then the same components before the test-data change."""
    if not isinstance(current, dict) or not PRE_TEST_DATA.keys() <= current.keys():
        return (current,)
    return (current, {**current, **PRE_TEST_DATA})


# Main 01ae5d0, before storage/lifecycle-only changes. The two new provenance
# entries did not exist in that layout. Keep all other components exact.
PRE_FOOTPRINT = {
    'policy_coverage.py': '4bef5ce356d3004b00d307b6c34c3e418f9ec02bedb1c4708285aee6181a6f49',
    'PerTestCoverage.java': '1e940e096effde6bdfd59ea8465ff7728537eda7460cc9b96bf9604d3f65bb76',
    'java_maven.py': 'fbe13ded0601be99ca5684d9a867e4e18f289537b6bfb40fb86dfc3eafb7182a',
    'java_worker.py': 'd62468de6dfa7897deb0bbcce4567063a7e6836494319fa6728b34653ab9475f',
    'compilation.py': 'e76f7debb3201fc4b636479a42ec0f87409061c5fda4a62a95e74a67c1c64320',
    'cache.py': '5a5396703aab5a9060b76e87ce7a459e6307d2849db770bdfc086578997526cc',
}


def pre_footprint_provenance(current):
    return {**{k:v for k,v in current.items() if k not in ('io.py', 'compile_events.py')}, **PRE_FOOTPRINT}


def _matches(previous, current):
    return any(_matches_layout(previous, layout) for layout in test_data_layouts(current))


def _matches_layout(previous, current):
    if previous == current or any(previous == {**current, **era} for era in HISTORICAL):
        return True
    if not PRE_FOOTPRINT.keys() <= current.keys():
        return False
    old = pre_footprint_provenance(current)
    return previous == old or any(previous == {**old, **era} for era in HISTORICAL)


def cached_survival_record(adapter, exp, index, group, methods):
    """Read a compatible full-denominator cache; caller rejects cumulative-rule records.

    Keeping omission validation separate lets dispatch await an earlier result
    instead of needlessly replacing a valid sequential cache with extra tests.
    """
    record = read_json(exp/f'results/raw/{index}-{group}.json', {})
    if record.get('status') != 'evaluated' or not record.get('input_sha256') or not record.get('runner_sha256'):
        return None
    commit = read_json(exp/f'results/builds/{index}.json', {})
    if (record.get('sha') != commit.get('sha')
            or {t['id'] for t in record.get('methods', [])} != {t['id'] for t in methods}
            or record['input_sha256'] not in adapter.run_fingerprints(methods)
            or not survival_provenance_matches(record['runner_sha256'], adapter.provenance())):
        return None
    return record


PRE_BATCH = {'java_maven.py': 'ee9a09ff0719b4ddef84e1197d1dc0c5d1ee6c82c1a7c4f0f469c7f17a5300f1', 'policy_coverage.py': '4bef5ce356d3004b00d307b6c34c3e418f9ec02bedb1c4708285aee6181a6f49', 'PerTestCoverage.java': '1e940e096effde6bdfd59ea8465ff7728537eda7460cc9b96bf9604d3f65bb76'}


def survival_provenance_matches(previous, current):
    # New batch behavior is opt-in. Legacy worker/selection semantics did not
    # change; compare every unrelated provenance component exactly as before.
    return _matches(previous, current) or _matches(previous, {**current, **PRE_BATCH})


# These exact revisions only add opt-in production coverage. Preserve the
# historical scope-mode record bytes. A later implementation gets its own hash.
_SCOPE_EQUIVALENT = {
    # Draining diagnostics preserves completed measurements.
    # SnapshotCompiler.java
    '2bc5f55af7dede1625f303ab4185ba1aca345d8a0834f2462f5befd56188c857':
        'ac9eb8848fbba506a124c55b999a5b9a317f3302ad8735e59c7e6bde709a2f14',
    # DependencySources.java
    '659014c72e88f5ef05f49823264d5485f243295143ac0d9224cb1a63bf121237':
        '451099988f6a247d3820ff0ca38b0ea68f01057a93e515c82e34b3236acfe836',
    # batch.py
    '6cbf7d5dcaa136f148e63dedb04f47618ab3ee4354e630e20b20dc36a1876997':
        'ca2b556f923a56a428fff5d93737df253bd8ac694cbdc9d4309988f6d7c4f86f',
    # java_maven.py
    '28f4a4ad6145ec377513bf2cb128263d71e918bd40065daba3433842d22d792d':
        'b44593dba082d9e85b86eb2c2182ef3aa363ee7ad41e26133514af2c09aa6d47',
    # policy_coverage.py
    '106ae3ffefc7036e663e346fde23bf0f0a9186615dc6658bba988ac07ffe94c7':
        '0ae99b4f0e9817de8f0fbef74d368ef22ffa729ed6be0ad834382c49550838ea',
    # PerTestCoverage.java
    '1c780521de8bce26eb012c2fd20c08c03d42b527de9b4d39ebe64e35681f43f2':
        'ded7259fc81d237334e543defc8eb5b215de0ec2e8f1229171da1ea97524156f',
}


def scope_compatible_fingerprint(digest):
    return _SCOPE_EQUIVALENT.get(digest, digest)

# Frozen-tree isolation preserves the original measurement keys for these exact
# revisions. Further changes must be evaluated independently in both universes.
_FROZEN_TREE_EQUIVALENT = {
    # policy_coverage.py — parallel scheduling and synchronization only.
    'b0782d0798a139534c178e78cfe8f26b2f1c7fe3796baff1f7daaa7e12ca9050':
        'fa05a373e8f93798d2884f924b883dcf667ddcca6a1274c7606e483f29d7004d',
    # dependencies.py — parallel scheduling and synchronization only.
    '542162a17b70c427694a0c2fceedee196aa221fc4e40e0645b02db0391ada23e':
        '36b044c0989f75ebea73f00cc87767322211cd6d5a70f5cd0f4670087122f4da',
    # cache.py — parallel scheduling and synchronization only.
    '9094d087a5902e3cc64a4135a3e078b93dfca1d0e3121234e29b1816541fe099':
        '50a8048fb25ffa0d66b2a15b075ffc4aa9ef07f263bf775d33713f7fb4ef00e8',
    # maven_dependencies.py — parallel scheduling and synchronization only.
    '0b3b12b06ef332ae9ccaca7916cc167c2fcbe09e7de080b293098de048f2b6c2':
        'e1d40e13d54a3fbedd070cb862a0c03845c52daa9d3bcb719b7ca4d423e2518a',
    # io.py writing text that holds half of a surrogate pair with that half
    # escaped, where it raised before. No record was written from such text, and
    # every other text is written byte for byte as before.
    '624d2b27602c8b27d827b455f4b3c471f39d2356a577ced87b27c718bed9574e':
        'b5ed89a3a26e4e7c154acad5aff350ca476ec3a794b34e7834df24635d099bc5',
    # java_maven.py
    '0b202e9452a6b884258a4750f22e8b399de1baa6b3b9cf8725e66d009da6637e':
        '28f4a4ad6145ec377513bf2cb128263d71e918bd40065daba3433842d22d792d',
    # java_maven.py without dead-method bookkeeping: run_group requests every
    # method at every evaluated commit. Compilation, execution and coverage of
    # a requested method are unchanged, so screening evidence stays reusable.
    'c7e731fb64612c3b7a80744e2d86310551f9ff5ac536c52074d19009d9f3aeb2':
        '28f4a4ad6145ec377513bf2cb128263d71e918bd40065daba3433842d22d792d',
    # java_maven.py admitting screening records written before PRE_FILE_UNITS,
    # and stating SURVIVAL_JVM_TEST_TIERS in the job of a survival batch. The
    # first adds accepted record keys only; the second does nothing unless that
    # variable is set, and batch records are then keyed by it (stages/batch.py).
    '3535a703d5fe827e8b48d53d36b7d5e09f57e18e9ff463ce4818f286153fd4cc':
        '28f4a4ad6145ec377513bf2cb128263d71e918bd40065daba3433842d22d792d',
    # snapshot_compile.py starting its inventory and compile helpers on the first
    # JIT tier, with one compiler thread and the serial collector, unless the
    # runner's environment configures either. Only the helper JVM's own startup
    # options changed: javac gets the same sources and options and writes the
    # same class files and diagnostics.
    'cd4b44110dc2d7557ce75b82f1e557a4366a0fd48672c80c788110b3d7ef1888':
        'c9f95c28d99e5d097f9aa84e81527ce702c6a31f17664a8c309869d6c819452b',
    # policy_coverage.py able to start a survival batch's test JVMs on the first
    # JIT tier. It does so only for a job the host marked with that profile
    # (SURVIVAL_JVM_TEST_TIERS=first), which batch records are keyed by; any
    # other job launches as before.
    '5fee7820bc5649f05d004cd31c3487a9bf24065ba48b59be3d9d493e46e1a89b':
        'dc18c7933b29320af06986064bd14169ee533b4587570da30c3673ecd75cacc0',
    # policy_coverage.py running each group of a failed survival chunk again in a
    # JVM of its own, with twice the heap, before it falls back to the test
    # launcher. A batch without a failed chunk launches and records as before.
    # A group the previous revision lost has rows without lines, which are
    # measured again whatever their key, so records keyed by it stay valid.
    '91d65e2a36bb66c7818fe5d014edafafdbc398d24ada91a5fddf15264a60d288':
        'dc18c7933b29320af06986064bd14169ee533b4587570da30c3673ecd75cacc0',
    # java_worker.py
    '5a517fe657a1fbf2a5015371037315e50edbbf9d5d73d37cb88daf7c4a2376d8':
        '6d79a1f3858e6c19dcab5c853a31b0f26a191d7bb465536e1b5b53d114555167',
    # java_worker.py judging every method of a screened generated file an error
    # when its run left an unreadable launcher report, where the worker failed
    # before. A run with readable reports is judged and recorded as before, and
    # an unreadable report outside screening still fails the worker.
    'a0dac4d48fcb75d91947d000eb60938242224aec567c7ba1f0a67e608c1d16e6':
        '96433cbd857e790347e819fc482296a44002652bebb313f0a07f73a68d658fdc',
    # policy_coverage.py
    'd0ea96ea361a4aee3106accf894b4f3fad4c946da89dc48efb63d2380f12ab02':
        '106ae3ffefc7036e663e346fde23bf0f0a9186615dc6658bba988ac07ffe94c7',
    # PerTestCoverage.java
    'e20d02cdde5f910939230b2e3a12baa9e2e770e2780c73075a842c56c1f82da4':
        '1c780521de8bce26eb012c2fd20c08c03d42b527de9b4d39ebe64e35681f43f2',
    # batch.py keying its rows by SURVIVAL_JVM_TEST_TIERS when that profile is
    # set, and auditing a stage's rows without their coverage for single-stage
    # runs. The default profile adds nothing to the key and measures as before.
    '04d7e652ae23e52754697fffc1060776c2eed91d60441721155c069deec734f5':
        'a29009b0b79370f87bab08fc6b9938f4557d18372c4e3fe3456c14aa0de8dd39',
    # batch.py requiring usable lines of every passing anchor row also under
    # `control_failures: exclude`, in the control cache and its audit, and
    # repairing only those rows: the saved verdicts of the excluded ones stand
    # unexecuted. It only refuses to reuse such a measurement; every record it
    # accepts is the one the previous revision accepted, and a measurement it
    # repairs keeps the verdicts the previous revision recorded.
    'd78cfeda748983c0ec46ee5eb9434c8839360fe289e2a1fe2d27834fb77428b8':
        'a29009b0b79370f87bab08fc6b9938f4557d18372c4e3fe3456c14aa0de8dd39',
    # batch.py measuring the anchor (index 0) in the survive stage, after the
    # control stage was removed. The anchor job sends the same methods, sha and
    # options as control did, and every later index is measured as before; the
    # anchor row is now audited for usable lines like every other row.
    '542dd173be573a5b77daf725863b361e6b545b9223b23728359a0d4bdb70a4c2':
        'a29009b0b79370f87bab08fc6b9938f4557d18372c4e3fe3456c14aa0de8dd39',
    # batch.py projecting a group's line map from its methods passing at t
    # only. The projection reads saved rows; what a batch measures, records and
    # is keyed by is unchanged, and every frozen method is still requested.
    # Whether the line map is unavailable is decided over those methods too.
    '545d9b9757e9406c41f124a8e69a5eaad0fe3545c49bc319394a88b7101d4773':
        'a29009b0b79370f87bab08fc6b9938f4557d18372c4e3fe3456c14aa0de8dd39',
    # batch.py
    '5a582c2814c3664f72d98ca865b4e51c2fed552e0bb8a587dca0423bbd83cccc':
        '6cbf7d5dcaa136f148e63dedb04f47618ab3ee4354e630e20b20dc36a1876997',
    # batch.py with optional display-only projection memoization. Both
    # coverage universes still measure and publish the same batch records.
    '42263d6fc1b53eeb901dfba519377bd5c496fe4b0bbcba9838d1a954765262a0':
        '6cbf7d5dcaa136f148e63dedb04f47618ab3ee4354e630e20b20dc36a1876997',
    # docker.py
    '8b94985fd55723af2f5f8832efcf165dec3933a25338a31f392e81db65bc6f3d':
        '8ffe7dd59a13a8f7e8ab203777dc031be8627a3b07b516737c333f1ff2bfe8c1',
    # test_data_runtime.py
    'f1afbc769df49b86d0f0b199678f5a9c8e522cef2efe5aa460a56b02a2ced855':
        None,
}


def frozen_tree_fingerprint(digest):
    return _FROZEN_TREE_EQUIVALENT.get(digest, digest)
