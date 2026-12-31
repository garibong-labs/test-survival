"""Strict YAML schema and cumulative configuration fingerprints."""
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re

import yaml

STAGES = ('prepare', 'scope', 'generate', 'survive', 'cover', 'report')
# Stage positions of the configuration fingerprints. The removed screen and
# control stages keep their slots, so the hash inputs of the stages after them
# keep their shape. The generate stage now fixes the generated populations, so
# its stage fingerprint is taken at the screen slot (see stage_inputs).
HASH_ORDER = ('prepare', 'scope', 'generate', 'screen', 'control', 'survive', 'cover', 'report')
MISSING = object()


class ConfigError(ValueError):
    pass


def expand_path(path, field):
    try:
        return Path(path).expanduser()
    except RuntimeError as exc:
        raise ConfigError(f'{field}: cannot expand home directory in {str(path)!r}') from exc


class Configuration(dict):
    """Resolved values for execution, retaining explicitly supplied hash inputs."""

    def __init__(self, resolved, written):
        self._explicit = set(written)
        self._written = deepcopy(written)
        self._initial = deepcopy(resolved)
        self._written_keys = {}
        self._path_values = {}
        self._path_key_prefix = None
        dict.__init__(self, {key: self._wrap(value, written.get(key, MISSING)) for key, value in resolved.items()})

    @staticmethod
    def _wrap(value, written):
        if isinstance(value, Configuration):
            return value
        if isinstance(value, dict):
            return Configuration(value, written if isinstance(written, dict) else {})
        if isinstance(value, list):
            supplied = written if isinstance(written, list) else []
            return [Configuration._wrap(v, supplied[i] if i < len(supplied) else MISSING) for i, v in enumerate(value)]
        return value

    def _key(self, key):
        return str(expand_path(key, self._path_key_prefix)) if self._path_key_prefix else key

    def __getitem__(self, key):
        return dict.__getitem__(self, self._key(key))

    def __contains__(self, key):
        return dict.__contains__(self, self._key(key))

    def get(self, key, default=None):
        return dict.get(self, self._key(key), default)

    def __setitem__(self, key, value):
        if self._path_key_prefix:
            written = key
            key = self._key(key)
            if key != written:
                self._written_keys[key] = written
        self._path_values.pop(key, None)
        self._explicit.add(key)
        self._written[key] = deepcopy(value)
        dict.__setitem__(self, key, self._wrap(value, value))

    def __delitem__(self, key):
        key = self._key(key)
        dict.__delitem__(self, key)
        self._explicit.discard(key)
        self._written_keys.pop(key, None)
        self._path_values.pop(key, None)

    def update(self, *args, **kwargs):
        for key, value in dict(*args, **kwargs).items():
            self[key] = value

    def setdefault(self, key, default=None):
        if key not in self:
            self[key] = default
        return self[key]

    def pop(self, key, *default):
        key = self._key(key)
        value = dict.pop(self, key, *default)
        self._explicit.discard(key)
        self._written_keys.pop(key, None)
        self._path_values.pop(key, None)
        return value

    def popitem(self):
        key, value = dict.popitem(self)
        self._explicit.discard(key)
        self._written_keys.pop(key, None)
        self._path_values.pop(key, None)
        return key, value

    def clear(self):
        dict.clear(self)
        self._explicit.clear()
        self._written_keys.clear()
        self._path_values.clear()

    def __ior__(self, other):
        self.update(other)
        return self

    def __deepcopy__(self, memo):
        clone = Configuration({}, {})
        memo[id(self)] = clone
        clone._explicit = self._explicit.copy()
        clone._written = deepcopy(self._written, memo)
        clone._initial = deepcopy(self._initial, memo)
        clone._written_keys = self._written_keys.copy()
        clone._path_values = deepcopy(self._path_values, memo)
        clone._path_key_prefix = self._path_key_prefix
        clone.keep_work = getattr(self, 'keep_work', False)
        for key, value in self.items():
            dict.__setitem__(clone, key, deepcopy(value, memo))
        return clone


def as_written(value, *, include_defaults=False):
    if isinstance(value, Configuration):
        result = {}
        for key, item in value.items():
            supplied = as_written(item, include_defaults=include_defaults)
            if isinstance(item, list) and key in value._path_values:
                supplied = [value._path_values[key].get(v, v) for v in item]
            scalar_or_list = not isinstance(item, dict) and (not isinstance(item, list) or all(not isinstance(v, (dict, list)) for v in item))
            if scalar_or_list and key in value._written and item == value._initial.get(key, MISSING):
                supplied = value._written[key]
            if include_defaults or key in value._explicit or (isinstance(item, Configuration) and supplied) or item != value._initial.get(key, MISSING):
                result[value._written_keys.get(key, key)] = supplied
        return result
    if isinstance(value, dict):
        return {key: as_written(item, include_defaults=include_defaults) for key, item in value.items()}
    if isinstance(value, list):
        return [as_written(item, include_defaults=include_defaults) for item in value]
    return value


yaml.SafeDumper.add_representer(Configuration, lambda dumper, value: dumper.represent_dict(as_written(value)))


@dataclass(frozen=True)
class Field:
    kind: object
    default: object = MISSING
    choices: tuple = ()
    minimum: float | None = None
    nullable: bool = False


def enum(default, *choices):
    return Field(str, default, choices)


def integer(default, minimum=1, nullable=False):
    return Field(int, default, minimum=minimum, nullable=nullable)


DOCKER = {
    'compose_files': Field(list, []), 'service': Field(str, 'ktester'),
    'image': Field(str, None, nullable=True), 'mounts': Field(dict, {}),
    'env_file': Field(str, None, nullable=True),
    'm2_volume': Field(str, 'survival-m2'),
}
DEV_GROUP = {
    'name': Field(str), 'display': Field(str, None, nullable=True),
    'denominator': enum('project', 'project', 'scope-targeted', 'coverage-scoped'),
    'derive_from': Field(str, None, nullable=True), 'frozen': Field(bool, True),
}


# Read only for project.language: javascript. Absent from a Java configuration's
# written YAML, so its defaults never enter the stage hashes of Java experiments.
JAVASCRIPT = {
    'sources': Field(list, ['src']), 'extensions': Field(list, ['.js', '.mjs', '.cjs']),
    'test_dir': Field(str, 'test'), 'test_pattern': Field(str, '**/*.test.js'),
    'dev_runner': enum('tap', 'tap', 'mocha'), 'dev_mocha_ui': enum('bdd', 'bdd', 'tdd', 'exports'),
    'import_rewrite': Field(dict, {}),
    'build_script': Field(str, 'build', nullable=True),
    'install': {'ignore_scripts': Field(bool, True)},
}
# Where an author tool's code must come from (tool_source.py): checked, never hashed.
TOOL_SOURCE_KEYS = ('tool_repo', 'tool_commit', 'tool_branch')
GENERATOR = {
    'name': Field(str), 'display': Field(str, None, nullable=True),
    'method': enum('ktester', 'ktester', 'ouedraogo', 'testpilot'),
    'impl': enum('author-tool', 'author-tool', 'native'),
    'tool_path': Field(str, None, nullable=True),
    # author-tool only: the repository, commit and (optionally) branch the
    # tool_path checkout must be (tool_source.py). Not result inputs, so they
    # enter no stage hash.
    'tool_repo': Field(str, None, nullable=True), 'tool_commit': Field(str, None, nullable=True),
    'tool_branch': Field(str, None, nullable=True),
    'params': Field(dict, {}),
    'docker': Field(dict, None, nullable=True),
    'rounds': {'max': integer(1), 'until_dev_matched': Field(bool, False),
               'stop_after_zero_compile': integer(2, 0)},
    'context': {'dependency_signatures': {'enabled': Field(bool, False), 'max_types': integer(15), 'max_lines': integer(400)}},
    'prompt': {'api_constraint': Field(bool, False), 'import_hints': Field(bool, False)},
    'postprocess': {'import_repair': {'enabled': Field(bool, False), 'passes': integer(2)}},
}
SCHEMA = {
    'policies': Field(dict, None, nullable=True),
    'name': Field(str),
    'project': {'repo': Field(str), 'language': enum('java', 'java', 'javascript'),
                'build': enum('maven', 'maven', 'npm', 'pnpm', 'yarn', 'auto'), 'module': Field(str, '.'),
                'test_framework': enum('auto', 'auto', 'junit5', 'junit4')},
    'anchor': Field(str),
    'range': {'branch': Field(str, 'origin/master'), 'end': Field(str, None, nullable=True),
              'mode': enum('first-parent', 'first-parent'), 'limit': integer(None, 1, True),
              'skip_untouched': enum('none', 'none', 'module', 'main-sources')},
    'scope': {'rule': enum('change-ranked', 'dedicated-test', 'change-ranked', 'explicit', 'all-eligible'),
              'rank_by': enum('change-count', 'change-count', 'method-count'),
              'min_methods': integer(3), 'exclude_accessor_heavy': Field(bool, True),
              'target_methods': Field(list, [50, 80]), 'max_classes': integer(10),
              'classes': Field(list, []), 'min_classes': integer(1), 'max_dev_scope': integer(400)},
    'dev': {'discovery': enum('source', 'source', 'build'), 'denominator': enum('project', 'project', 'scope-targeted', 'coverage-scoped'), 'stable_runs': integer(1),
            'groups': Field(list, []), 'unmapped': enum('error', 'error', 'exclude'), 'exclude': Field(list, [])},
    'model': {'provider': enum('openrouter', 'openrouter'), 'name': Field(str, 'openai/gpt-oss-120b'),
              'env_file': Field(str, None, nullable=True),
              'env_key': Field(str, 'OPENROUTER_API_KEY'),
              # Further fields of every model request's body (model/request.py). Empty by
              # default: nothing more is sent and no hash sees it.
              'request': Field(dict, {})},
    'generators': Field(list, []),
    'population': {'dedup': enum('exact-body', 'exact-body'),
                   'matching': enum('none', 'none', 'subsample-to-dev'), 'exclude': Field(dict, {})},
    'survival': {'selection': enum('all', 'all', 'affected'), 'execution': enum('legacy', 'legacy', 'batch'), 'definition': enum('per-commit-fixed-denominator', 'per-commit-fixed-denominator'),
                 'flaky_rerun': integer(1, 0), 'build_fail': enum('carry-over', 'carry-over'),
                 'test_timeout': integer(None, 1, True),
                 'environment_errors': {'patterns': Field(list, []), 'max_reruns': integer(3, 0),
                                        'backoff_seconds': Field(float, 5, minimum=0)}},
    'coverage': {'universe': enum('scope', 'scope', 'production'), 'changed_line': Field(bool, True), 'at_anchor': Field(bool, True),
                 'groups': enum('executed', 'executed')},
    'javascript': JAVASCRIPT,
    'runner': {
        'docker': DOCKER,
        'javac_mode': enum('subprocess', 'subprocess', 'reused-jvm'),
        'reuse': {'checkouts': Field(str, None, nullable=True), 'classpath_cache': Field(str, None, nullable=True)},
        'workers': {key: integer(4) for key in ('build', 'survive', 'cover')},
        'timeouts': {'build': integer(600), 'compile': integer(300), 'test_class': integer(120)},
        'jvm': {key: Field(str, value) for key, value in [('launcher', '1g'), ('javac', '512m'), ('jacoco', '1g')]},
        'cache': {'classpath': enum('pom-sha256', 'pom-sha256', 'none'),
                  'node_modules': enum('lockfile-sha256', 'lockfile-sha256')},
    },
}
PARAMS = {
    'testpilot': {'temperature': Field(float, 0, minimum=0), 'max_tokens': integer(16384),
                  'completions': integer(1), 'workers': integer(2),
                  'max_snippets': integer(3, 0), 'snippet_lines': integer(20)},
    'ktester': {'fix_tries': integer(5, 0), 'temperature': Field(float, 0.5, minimum=0), 'workers': integer(8)},
    'ouedraogo': {'temperature': Field(float, 0.7, minimum=0), 'max_tokens': integer(16384),
                  'prompts': Field(list, ['ZSL', 'FSL', 'CoT', 'ToT', 'GToT']), 'workers': integer(2)},
}
# Execution-only parameters kept out of the validated config unless written,
# so adding them does not change stage hashes of existing experiments.
OPTIONAL_PARAMS = {'ouedraogo': ('workers',), 'ktester': ('max_tokens',), 'testpilot': ('workers', 'template', 'time_limit')}
PARAMS['ktester'].update(max_tokens=integer(16384))
PARAMS['testpilot'].update(template=enum('singletest', 'singletest', 'suite'), time_limit=integer(18000))
# Implemented (method, impl) pairs per project language.
IMPLEMENTED = {'java': (('ktester', 'author-tool'), ('ouedraogo', 'native'), ('testpilot', 'native')),
               'javascript': (('ktester', 'native'), ('ouedraogo', 'native'), ('testpilot', 'author-tool'))}


def _validate(data, schema, prefix=''):
    if not isinstance(data, dict):
        raise ConfigError(f'{prefix or "config"}: expected a mapping')
    for key in data:
        if key not in schema:
            raise ConfigError(f'{prefix}{key}: unknown key; allowed keys: {", ".join(schema)}')
    result = {}
    for key, spec in schema.items():
        path = prefix + key
        if isinstance(spec, dict):
            result[key] = _validate(data.get(key, {}), spec, path + '.')
            continue
        value = data.get(key, MISSING)
        if value is MISSING:
            if spec.default is MISSING:
                raise ConfigError(f'{path}: required')
            value = deepcopy(spec.default)
        if value is None and spec.nullable:
            result[key] = None
            continue
        valid = type(value) is spec.kind
        if spec.kind is float:
            valid = type(value) in (int, float) and math.isfinite(value)
        if not valid or (spec.kind is str and not value.strip()):
            raise ConfigError(f'{path}: expected nonempty {spec.kind.__name__}')
        if spec.choices and value not in spec.choices:
            raise ConfigError(f'{path}: allowed values: {", ".join(spec.choices)}')
        if spec.minimum is not None and value < spec.minimum:
            raise ConfigError(f'{path}: must be >= {spec.minimum}')
        result[key] = value
    return result


def _strings(values, path):
    if any(type(s) is not str or not s.strip() for s in values):
        raise ConfigError(f'{path}: expected a list of nonempty strings')
    if len(set(values)) != len(values):
        raise ConfigError(f'{path}: duplicate entries are not allowed')


def _docker(data, prefix):
    docker = _validate(data, DOCKER, prefix+'.')
    _strings(docker['compose_files'], prefix+'.compose_files')
    if docker['compose_files'] and docker['image']:
        raise ConfigError(prefix+': compose_files and image are alternatives')
    for host,target in docker['mounts'].items():
        if not isinstance(host,str) or not isinstance(target,str) or not expand_path(host, prefix+'.mounts').is_absolute() or not target.startswith('/'):
            raise ConfigError(prefix+'.mounts: expected absolute host path -> absolute container path')
    if len({str(expand_path(host, prefix+'.mounts')) for host in docker['mounts']}) != len(docker['mounts']):
        raise ConfigError(prefix+'.mounts: duplicate host paths after expanding ~')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]+', docker['m2_volume']):
        raise ConfigError(prefix+'.m2_volume: expected a named Docker volume')
    return docker


def _expand_paths(config):
    """Expand host paths for execution while hashing the YAML as written."""
    def expand(path, prefix):
        return str(expand_path(path, prefix)) if path and path.startswith('~') else path

    def field(node, name, prefix):
        value = node[name]
        resolved = [expand(p, prefix+'.'+name) for p in value] if isinstance(value, list) else expand(value, prefix+'.'+name)
        if isinstance(value, list):
            node._path_values[name] = dict(zip(resolved, value))
        dict.__setitem__(node, name, resolved)
        node._initial[name] = deepcopy(resolved)

    def docker(node, prefix):
        field(node, 'compose_files', prefix)
        field(node, 'env_file', prefix)
        mounts = node['mounts']
        mounts._path_key_prefix = prefix+'.mounts'
        for host in list(mounts):
            resolved = expand(host, prefix+'.mounts')
            if resolved == host:
                continue
            dict.__setitem__(mounts, resolved, dict.pop(mounts, host))
            mounts._initial[resolved] = mounts._initial.pop(host)
            mounts._written[resolved] = mounts._written.pop(host)
            mounts._explicit.discard(host)
            mounts._explicit.add(resolved)
            mounts._written_keys[resolved] = host

    field(config['project'], 'repo', 'project')
    field(config['model'], 'env_file', 'model')
    for name in ('checkouts', 'classpath_cache'):
        field(config['runner']['reuse'], name, 'runner.reuse')
    docker(config['runner']['docker'], 'runner.docker')
    for index, group in enumerate(config['generators']):
        prefix = f'generators[{index}]'
        field(group, 'tool_path', prefix)
        if group['docker'] is not None:
            docker(group['docker'], prefix+'.docker')
    return config


def _group_name(name, names, prefix):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*',name) or name in names:
        raise ConfigError(prefix+'name: must be unique across developer and generator groups and contain only letters, digits, _ or -')
    names.add(name)


def developer_groups(config):
    return config['dev']['groups']


def group_names(config):
    return [g['name'] for g in [*developer_groups(config),*config['generators']] if g.get('frozen', True)]


def group_labels(config):
    return {g['name']:g['display'] for g in [*developer_groups(config),*config['generators']]}


def generator_config(config, generator):
    """A generator's Docker mapping replaces the runner mapping, in a copy."""
    result=deepcopy(config)
    if generator.get('docker') is not None:
        result['runner']['docker']=deepcopy(generator['docker'])
    return result


# Values of the cumulative survival rule, removed from the tool.
REMOVED_VALUES = {('survival', 'definition'): ('cumulative-fixed-denominator', 'per-commit-fixed-denominator'),
                  ('coverage', 'groups'): ('alive-entering', 'executed')}
LAST_CUMULATIVE_COMMIT = 'b1174d6'
# Part of the identity of survive, cover and report (see stage_inputs).
SURVIVAL_RULE = 'per-commit'
# Survive measures the anchor t as its first index (no separate stage runs the
# frozen methods there first). Part of the same identity.
ANCHOR_RULE = 'measured-in-survive'
LAST_CONTROL_COMMIT = '4cc0b43'
# From t on a group is its frozen methods that pass at t: the denominator of
# survival and the methods whose lines are the group's coverage. A method that
# does not pass at t is an outcome of generation (tests-at-t) and is in no later
# count. Before, such a method stayed in the denominator as broken at index 0
# and its lines counted for the group. Part of the same identity.
FOLLOWED_RULE = 'passing-at-t'
# Every generated test counted by parsing and every developer test the build
# runs at t enter the denominator; nothing is filtered by running it first.
POPULATION_RULE = 'every-test-at-t'
# node-tap developer files run one per process. While they shared a process, a
# plan or an early end of one file's root test dropped the tests of the files
# after it, so a scope completed then may have frozen only part of the
# developer tests. Part of the identity of scope and of the stages that read
# the frozen developer tests, for experiments whose developer runner is node-tap.
TAP_RULE = 'process-per-file'
# A Mocha run that Mocha itself gives up (a test threw after it had passed) is
# not complete: its files run one at a time. While such a run counted as
# complete, the tests of the files after that test were missing from it, so a
# scope completed then may have frozen only part of the developer tests and a
# survive may have recorded tests that never ran as failed. Part of the identity
# of scope and of the stages that read the frozen developer tests where the
# developer runner is Mocha, and of survive and the stages after it wherever
# generated tests (always Mocha) are measured.
MOCHA_RULE = 'files-alone-when-given-up'
# Generated Mocha files run one per process. While the files of a group shared
# a process, a file that replaced a module the others load (a stub left in
# require.cache) failed their tests, and whether that happened at a commit
# depended on whether the run was given up there and the files ran alone. Part
# of the identity of survive and the stages after it wherever generated tests
# are measured, and of a saved measurement of a generated group.
GENERATED_RULE = 'process-per-file'
# A JavaScript test run leaves the checkout as the build left it: what a test
# file wrote into the package (a file replaced, removed or added, a package
# installed) is put back after every generated file and after a developer
# group. Before, such a change stayed for every test that ran at the commit
# after it. The tree is the one recorded when the checkout was built: a
# checkout without that record is extracted and built again, never taken as it
# is, and the developer tests of t are placed once the checkout of t is on
# record. Part of the identity of survive and the stages after it wherever
# generated tests are measured, and of every saved measurement.
CHECKOUT_RULE = 'restored-to-the-build-on-record'
# JavaScript coverage keeps the production lines that run outside every test
# (while the test files and the package load, in "before all", "after all" and
# "after each" hooks) and counts them for the group whose tests ran in that
# process. Before, they were dropped, so a top-level statement of a module was
# a group's line only when one of its tests loaded the module again inside its
# body, and groups were compared on unequal terms. Part of the identity of
# survive (which records these lines) and the stages after it for every
# JavaScript experiment, and of every saved measurement.
OUTSIDE_RULE = 'lines-outside-tests-kept'
# The JavaScript KTester repair loop takes a test file as passed when at least
# nine in ten of its tests pass at t, as the author tool does for a test class
# (`passrate<0.9` is an execution error in its `post_process.py`), and repairs
# it no further. Before, it went on until every test passed, so a file the
# author tool would have left alone was sent to the model again with the
# failures of its last tests. Part of the identity of what a JavaScript KTester
# group generated, and so of every stage from generate on. A round says the rule
# it was repaired by, and one of another rule is not kept or gone on with: the
# changed identity alone would bring a run back to generate, which would take
# the saved records of the round, with the files the other rule kept, as they are.
KTESTER_REPAIR_RULE = 'passed-at-the-pass-rate-of-the-author-tool'
LAST_SCREEN_COMMIT = '90066f8'


def validate(data):
    data = as_written(data)
    for (section, key), (removed, current) in REMOVED_VALUES.items():
        # A root that is not a mapping is reported by the schema check below.
        if isinstance(data, dict) and isinstance(data.get(section), dict) and data[section].get(key) == removed:
            raise ConfigError(f'{section}.{key}: {removed} was removed; this tool judges every method at every evaluated commit '
                              f'({section}.{key}: {current}). The last tool commit supporting {removed} is {LAST_CUMULATIVE_COMMIT}')
    if isinstance(data, dict) and isinstance(data.get('survival'), dict) and 'control_failures' in data['survival']:
        raise ConfigError('survival.control_failures was removed with the control stage: every generated and developer '
                          'test stays in the denominator, and survive measures t as index 0, where a method that does '
                          'not pass counts as broken. Delete the key. The last tool commit '
                          f'supporting it is {LAST_CONTROL_COMMIT}')
    if isinstance(data, dict) and 'screen' in data:
        moved = sorted(k for k in (data['screen'] or {}) if k in ('dedup', 'matching', 'exclude')) if isinstance(data['screen'], dict) else []
        raise ConfigError('screen was removed with the screen stage: generated tests are counted by parsing at the end of '
                          'generate, without running them, and survive judges every one of them from t (index 0). '
                          + (f'Move {", ".join("screen."+k for k in moved)} to population. ' if moved else '')
                          + 'screen.stable_runs has no replacement. The last tool commit '
                          f'supporting screen is {LAST_SCREEN_COMMIT}')
    c = _validate(data, SCHEMA)
    # Scope is the historical wire format, including when requested explicitly.
    if c['coverage']['universe'] == 'scope':
        c['coverage'].pop('universe')
        if data.get('coverage', {}).pop('universe', None) and not data['coverage']:
            data.pop('coverage')
    elif c['survival']['execution'] != 'batch' and not c['policies']:
        raise ConfigError('coverage.universe: production requires survival.execution: batch')
    if c['policies'] is not None:
        from .policy.config import validate as validate_policies
        c['policies'] = validate_policies(c['policies'])
    language = c['project']['language']
    if (language == 'java') != (c['project']['build'] == 'maven'):
        raise ConfigError('project.language/project.build: implemented: java/maven, and javascript with npm, pnpm, yarn or auto')
    # A key written without a value is the key left out, as a configuration
    # written out with its defaults has it: it is dropped from the written
    # keys, so it is never part of the survive, cover and report hashes.
    if 'test_timeout' in data.get('survival', {}) and data['survival']['test_timeout'] is None:
        del data['survival']['test_timeout']
        if not data['survival']:
            data.pop('survival')
    if language != 'javascript' and c['survival']['test_timeout'] is not None:
        raise ConfigError('survival.test_timeout is implemented for JavaScript only; Java tests run within '
                          'runner.timeouts.test_class. Delete the key')
    if language == 'javascript':
        _javascript(c, data)
    module = Path(c['project']['module'])
    if module.is_absolute() or '..' in module.parts:
        raise ConfigError('project.module: expected a relative path without ..')
    targets = c['scope']['target_methods']
    if len(targets) != 2 or any(type(n) is not int or n < 1 for n in targets) or targets[0] > targets[1]:
        raise ConfigError('scope.target_methods: expected [positive minimum, maximum >= minimum]')
    if c['scope']['rule'] != 'all-eligible' and c['scope']['min_classes'] > c['scope']['max_classes']:
        raise ConfigError('scope.min_classes: must be <= scope.max_classes')
    _strings(c['scope']['classes'], 'scope.classes')
    if c['scope']['rule'] == 'explicit' and not c['scope']['classes']:
        raise ConfigError('scope.classes: required nonempty list for explicit scope')
    raw_dev=data.get('dev',{})
    if 'groups' in raw_dev and 'denominator' in raw_dev:
        raise ConfigError('dev: use groups or denominator shorthand, not both')
    if 'groups' in raw_dev and not c['dev']['groups']:
        raise ConfigError('dev.groups: expected at least one group')
    groups=c['dev']['groups'] if 'groups' in raw_dev else [{'name':'dev','denominator':c['dev']['denominator']}]
    names=set();resolved=[]
    for i,raw in enumerate(groups):
        prefix=f'dev.groups[{i}].';g=_validate(raw,DEV_GROUP,prefix)
        _group_name(g['name'],names,prefix)
        # Scope writes dev/{name}-excluded.csv, also on case-insensitive filesystems.
        if g['name'].lower() == 'dev-unmapped':
            raise ConfigError(prefix+'name: dev-unmapped is reserved for the shared baseline exclusion audit; choose another name')
        g['display']=g['display'] or ('Dev' if g['name']=='dev' else g['name'])
        resolved.append(g)
    links={g['name']:g['derive_from'] for g in resolved}
    for i,g in enumerate(resolved):
        seen={g['name']};source=g['derive_from']
        while source is not None:
            if source not in links:raise ConfigError(f'dev.groups[{i}].derive_from: expected a developer group name')
            if source in seen:raise ConfigError(f'dev.groups[{i}].derive_from: dependency cycle')
            seen.add(source);source=links[source]
    c['dev']['groups']=resolved
    if c['survival']['selection'] == 'affected' and c['survival']['execution'] != 'batch' and not data.get('policies'):
        raise ConfigError('survival.selection: affected requires survival.execution: batch for a baseline')
    _strings(c['survival']['environment_errors']['patterns'],'survival.environment_errors.patterns')
    generators = []
    for i, raw in enumerate(c['generators']):
        prefix = f'generators[{i}].'
        g = _validate(raw, GENERATOR, prefix)
        _group_name(g['name'],names,prefix)
        if g['docker'] is not None:g['docker']=_docker(g['docker'],prefix+'docker')
        implemented = IMPLEMENTED[language]
        if (g['method'], g['impl']) not in implemented:
            raise ConfigError(prefix + f'method/impl: not implemented for {language} in this version of the tool; implemented: '
                              + ', '.join('/'.join(pair) for pair in implemented))
        if g['impl'] == 'author-tool' and g['tool_path'] is None:
            raise ConfigError(prefix + 'tool_path: required for author-tool')
        for key in TOOL_SOURCE_KEYS:
            if g[key] is not None and g['impl'] != 'author-tool':
                raise ConfigError(prefix + key + ': only for author-tool')
        if g['tool_repo'] is not None and re.match(r'(?i)\s*(https?://[^/]*@|[a-z][a-z0-9+.-]*://[^/@]*:[^/@]*@)', g['tool_repo']):
            raise ConfigError(prefix + 'tool_repo: must not contain user information such as a token; give the address without it')
        if g['tool_commit'] is not None and not re.fullmatch(r'[0-9a-fA-F]{7,40}', g['tool_commit']):
            raise ConfigError(prefix + 'tool_commit: expected a commit hash of 7 to 40 hexadecimal digits')
        if language == 'javascript' and (g['prompt']['api_constraint'] or g['prompt'].get('import_hints')
                                         or g['context']['dependency_signatures']['enabled']
                                         or g['postprocess']['import_repair']['enabled']):
            raise ConfigError(prefix + 'prompt, context and postprocess options are implemented for Java only')
        if g['method'] == 'testpilot':
            if 'import_hints' in raw.get('prompt', {}):
                raise ConfigError(prefix+'prompt.import_hints: TestPilot always includes import hints')
            del g['prompt']['import_hints']
        elif g['prompt']['import_hints'] and g['method'] != 'ouedraogo':
            raise ConfigError(prefix+'prompt.import_hints: only supported for native Ouédraogo')
        g['display'] = g['display'] or g['name']
        given = set(g['params']) if isinstance(g['params'], dict) else set()
        g['params'] = _validate(g['params'], PARAMS[g['method']], prefix + 'params.')
        for key in OPTIONAL_PARAMS.get(g['method'], ()):
            if key not in given:
                g['params'].pop(key)
        if g['method'] == 'ktester' and g['impl'] == 'author-tool' and 'max_tokens' in given:
            raise ConfigError(prefix + 'params.max_tokens: for the native JavaScript KTester only; the author tool sends no limit')
        if g['params']['temperature'] > 2:
            raise ConfigError(prefix + 'params.temperature: must be <= 2')
        if language == 'javascript' and g['method'] == 'testpilot' and g['params']['completions'] > 100:
            raise ConfigError(prefix + 'params.completions: must be <= 100 for JavaScript TestPilot, whose tool sends one request for each')
        if g['method'] == 'ouedraogo':
            prompts = g['params']['prompts']
            _strings(prompts, prefix + 'params.prompts')
            if not prompts or set(prompts) - {'ZSL', 'FSL', 'CoT', 'ToT', 'GToT'}:
                raise ConfigError(prefix + 'params.prompts: allowed values: ZSL, FSL, CoT, ToT, GToT; list must be nonempty')
        generators.append(g)
    c['generators'] = generators
    if 'exclude' not in data.get('population', {}):
        c['population'].pop('exclude')
    else:
        from .rules.generated_exclusions import valid_selector
        for group, selectors in c['population']['exclude'].items():
            if group not in {g['name'] for g in generators}:
                raise ConfigError('population.exclude: keys must name configured generator groups')
            if type(selectors) is not list:
                raise ConfigError(f'population.exclude.{group}: expected a list of nonempty strings')
            _strings(selectors, f'population.exclude.{group}')
            if any(not valid_selector(s) for s in selectors):
                raise ConfigError(f'population.exclude.{group}: expected a class, Class#method, or relative Java file path')
    c['runner']['docker']=_docker(c['runner']['docker'],'runner.docker')
    for key, value in c['runner']['jvm'].items():
        if not re.fullmatch(r'[1-9][0-9]*[kKmMgG]?', value):
            raise ConfigError(f'runner.jvm.{key}: expected a positive JVM memory size, such as 512m or 1g')
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', c['model']['env_key']):
        raise ConfigError('model.env_key: expected an environment variable name')
    _model_request(c['model']['request'])
    return _expand_paths(Configuration(c, data))


# Request fields a generator or its tool sets itself: a second value for one of them
# would be sent by some generators and not by others.
MODEL_REQUEST_RESERVED = ('model', 'messages', 'temperature', 'max_tokens', 'max_completion_tokens',
                          'response_format', 'top_p', 'n', 'stream')


def _model_request(request):
    for key in request:
        if type(key) is not str or not key.strip():
            raise ConfigError('model.request: keys must be nonempty strings')
        if key in MODEL_REQUEST_RESERVED:
            raise ConfigError(f'model.request.{key}: set by the generators themselves; '
                              f'not allowed here: {", ".join(MODEL_REQUEST_RESERVED)}')
    try:
        json.dumps(request, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f'model.request: expected values that JSON can hold ({exc})') from exc
    _string_keys(request, 'model.request')


def _string_keys(value, path):
    """Every key of every mapping in a request field is a string, as JSON has them.

    YAML reads an unquoted `123:` as a number. JSON would write it as "123", so the
    request would hold what the configuration does not say, two keys could become one,
    and a mapping with keys of both kinds has no order to be hashed in."""
    if isinstance(value, dict):
        for key, inner in value.items():
            if type(key) is not str:
                raise ConfigError(f'{path}: the key {key!r} is not a string; write it in quotes')
            _string_keys(inner, f'{path}.{key}')
    elif isinstance(value, (list, tuple)):
        for index, inner in enumerate(value):
            _string_keys(inner, f'{path}[{index}]')


def _javascript(c, data):
    """Settings the JavaScript stages implement; the rest are Java-only."""
    js = c['javascript']
    for key in ('sources', 'extensions'):
        _strings(js[key], 'javascript.'+key)
        if not js[key]:
            raise ConfigError(f'javascript.{key}: expected a nonempty list')
    for key, value in js['import_rewrite'].items():
        if not isinstance(key, str) or not isinstance(value, str) or not key or not value:
            raise ConfigError('javascript.import_rewrite: expected module specifier -> module specifier')
    for path in [js['test_dir'], *js['sources']]:
        if Path(path).is_absolute() or '..' in Path(path).parts:
            raise ConfigError('javascript: folders must be relative paths without ..')
    if c['survival']['execution'] != 'batch':
        raise ConfigError('survival.execution: JavaScript projects are measured per test in one process per group; set batch')
    if c['survival']['selection'] != 'all':
        raise ConfigError('survival.selection: affected is implemented for Java only')
    if c['policies'] is not None:
        raise ConfigError('policies: regeneration policies are implemented for Java only')
    if c['population']['matching'] != 'none' or c['population'].get('exclude'):
        raise ConfigError('population.matching and population.exclude are implemented for Java only')
    if c['range']['skip_untouched'] == 'module':
        raise ConfigError('range.skip_untouched: for JavaScript use none or main-sources')
    if c['dev']['discovery'] != 'source' or c['dev']['exclude']:
        raise ConfigError('dev.discovery and dev.exclude are implemented for Java only')
    raw_groups = data.get('dev', {}).get('groups', [])
    if any(isinstance(g, dict) and (g.get('derive_from') or g.get('denominator') == 'coverage-scoped') for g in raw_groups) \
            or c['dev']['denominator'] == 'coverage-scoped':
        raise ConfigError('dev: derived and coverage-scoped developer groups are implemented for Java only')


class UniqueLoader(yaml.SafeLoader):
    """Reject duplicate YAML keys instead of silently accepting the last one."""


def _mapping(loader, node, deep=False):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            if key in result:
                raise ConfigError('YAML: duplicate mapping key')
            result[key] = loader.construct_object(value_node, deep=deep)
        except TypeError as exc:
            raise ConfigError('YAML: mapping keys must be scalar') from exc
    return result


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def load(path):
    path = expand_path(path, 'experiment path')
    if path.is_dir():
        path = path / 'experiment.yaml'
    try:
        data = yaml.load(path.read_text(), Loader=UniqueLoader)
    except yaml.YAMLError as exc:
        # Do not echo YAML lines: a mistakenly embedded credential must not leak.
        raise ConfigError(f'{path}: invalid YAML') from exc
    return validate(data)


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def range_fingerprint(config):
    return canonical_hash(as_written({k: config[k] for k in ('project', 'anchor', 'range')}, include_defaults=True))


TEST_JVM_TIERS = ('default', 'first')


def test_jvm_tiers(environment=None):
    """The JIT profile of the JVMs that run survival batches, chosen at launch.

    `SURVIVAL_JVM_TEST_TIERS=first` starts them on the first JIT tier. A test
    can observe that, so the profile is part of every batch measurement's
    identity: rows measured under one profile are never reused under another.
    It is not an experiment setting, and no stage or generation hash sees it.
    """
    value = (os.environ if environment is None else environment).get('SURVIVAL_JVM_TEST_TIERS') or 'default'
    if value not in TEST_JVM_TIERS:
        raise ConfigError('SURVIVAL_JVM_TEST_TIERS: allowed values: '+', '.join(TEST_JVM_TIERS))
    return value


def runner_inputs(runner):
    """The same result-affecting runner view for stage and evidence caches."""
    data = {k: v for k, v in runner.items() if k not in ('workers', 'reuse')}
    if data.get('javac_mode') == 'subprocess':
        data.pop('javac_mode')  # Keep old result fingerprints for the unchanged default.
    if 'docker' in data:
        data['docker'] = {k: v for k, v in data['docker'].items() if k not in ('mounts', 'env_file')}
        if not data['docker']:
            data.pop('docker')
    return data


def record_runner_inputs(runner):
    """Normalize operational values to legacy constants for cache compatibility.

    Fixed placeholders retain caches created with the old default runner; their
    values never depend on the experiment's scheduling or host-path settings.
    """
    data = runner_inputs(runner)
    data.update(workers={k: 4 for k in ('build', 'survive', 'cover')},
                reuse={'checkouts': None, 'classpath_cache': None})
    data['docker'] = {**data.get('docker', {}), 'mounts': {}, 'env_file': None}
    return data


def survival_inputs(config):
    """Resolved measurement settings with the historical legacy shape."""
    result = dict(config['survival'])
    if result.get('selection') == 'all': result.pop('selection', None)
    if result.get('execution', 'legacy') == 'legacy':
        result.pop('execution', None)
    return result


def omit_import_hints(group):
    """Remove this prompt-only input and any mapping introduced solely for it."""
    prompt = group.get('prompt', {})
    if 'import_hints' in prompt:
        del prompt['import_hints']
        if not prompt:
            del group['prompt']


def _written_hash_inputs(config):
    c = as_written(config)
    if not c.get('model', {}).get('request', True):
        # An empty mapping sends what no mapping sends.
        c['model'].pop('request')
        if not c['model']:
            c.pop('model')
    for group in c.get('generators', []):
        # Where the author tool must come from is checked before it runs
        # (tool_source.py); stating it never repeats a stage.
        for key in TOOL_SOURCE_KEYS:
            group.pop(key, None)
        if group.get('prompt', {}).get('import_hints') is False:
            omit_import_hints(group)
    return c


def result_inputs(config):
    """Hash result-affecting settings, excluding scheduling and host wiring."""
    c = _written_hash_inputs(config)
    c.pop('policies', None)
    if c.get('survival', {}).get('selection') == 'all': c['survival'].pop('selection')
    if c.get('survival', {}).get('execution') == 'legacy':
        c['survival'].pop('execution')
    for g in c.get('dev', {}).get('groups', []):
        if g.get('frozen', True):
            g.pop('frozen', None)
    if 'runner' in c:
        c['runner'] = runner_inputs(c['runner'])
        if not c['runner']:
            c.pop('runner')
    for g in c.get('generators', []):
        if g.get('docker') is not None:
            g['docker'] = {k: v for k, v in g['docker'].items() if k not in ('mounts', 'env_file')}
            if not g['docker']:
                g.pop('docker')
    model = c.get('model', {})
    model.pop('env_file', None)
    if 'model' in c and not model:
        c.pop('model')
    return c


def stage_inputs(c, stage, group=None, *, legacy=False):
    if stage not in STAGES:
        raise ConfigError(f'stage: allowed values: {", ".join(STAGES)}')
    # The generate stage fixes the generated populations, so its stage
    # fingerprint covers the population settings (the former screen slot). A
    # generator group's own fingerprint stays at the generate slot: counting
    # and filtering its tests never changes what it generated.
    index = HASH_ORDER.index('screen' if stage == 'generate' and group is None else stage)
    c = _written_hash_inputs(c) if legacy else result_inputs(c)
    for g in c.get('dev', {}).get('groups', []):
        if index <= 3 or g.get('frozen', True):
            g.pop('frozen', None)
    data = {k: c[k] for k in ('project', 'anchor', 'range', 'runner', 'javascript') if k in c}
    baseline = {k: c['dev'][k] for k in ('stable_runs', 'unmapped', 'discovery', 'exclude') if k in c.get('dev', {})}
    if baseline:
        data['dev'] = baseline
    if index >= 1:
        data.update({k: c[k] for k in ('scope', 'dev') if k in c})
        if any(g.get('denominator') == 'coverage-scoped' for g in c.get('dev', {}).get('groups', [])) and 'environment_errors' in c.get('survival', {}):
            data['survival'] = {'environment_errors': c['survival']['environment_errors']}
        if 'generators' in c:
            data['generators'] = [{k: g[k] for k in ('name', 'method') if k in g} for g in c['generators']]
    if index >= 2:
        selected = [g for g in c.get('generators', []) if group is None or g['name'] == group]
        if group is not None and not selected:
            raise ConfigError('group: expected a configured generator name')
        if 'model' in c:
            data['model'] = c['model']
        if 'generators' in c:
            data['generators'] = selected
    if index >= 3 and 'population' in c:
        data['population'] = c['population']
    if index == 1 or index >= 3:
        # Not at the generate slot, for the reason above.
        data['population_rule'] = POPULATION_RULE
    if index == 4 and c.get('survival', {}).get('execution') == 'batch':
        data['survival'] = {'execution': 'batch'}
        if c['survival'].get('selection') == 'affected': data['survival']['selection'] = 'affected'
    if index >= 5 and 'survival' in c:
        data['survival'] = c['survival']
    if index >= 4 and c.get('coverage', {}).get('universe') == 'production':
        data['coverage'] = {'universe': 'production'}
    if index >= 6 and 'coverage' in c:
        data['coverage'] = c['coverage']
    if index >= 7:
        data = c
    if index >= 5:
        # The rule is a default the YAML may omit, so the written keys alone
        # cannot tell these results from ones measured under the removed rule.
        data = {**data, 'survival_rule': SURVIVAL_RULE, 'anchor_rule': ANCHOR_RULE, 'followed_rule': FOLLOWED_RULE}
    if ((index == 1 or index >= 3) and c.get('project', {}).get('language') == 'javascript'
            and c.get('javascript', {}).get('dev_runner', 'tap') == 'tap'):
        # Not at the generate slot: what a group generated does not depend on it.
        data = {**data, 'tap_rule': TAP_RULE}
    if c.get('project', {}).get('language') == 'javascript':
        developer = c.get('javascript', {}).get('dev_runner', 'tap') == 'mocha'
        # Not at the generate slot either: the responses a group has are kept.
        if (developer and (index == 1 or index >= 3)) or (index >= 5 and (developer or c.get('generators'))):
            data = {**data, 'mocha_rule': MOCHA_RULE}
        if index >= 5 and c.get('generators'):
            data = {**data, 'generated_rule': GENERATED_RULE, 'checkout_rule': CHECKOUT_RULE}
        if index >= 5:
            data = {**data, 'outside_rule': OUTSIDE_RULE}
    if index >= 2 and any(g.get('method', 'ktester') == 'ktester' for g in selected):
        data['ktester_post_process_version'] = 1
    if (index >= 2 and c.get('project', {}).get('language') == 'javascript'
            and any(g.get('method', 'ktester') == 'ktester' for g in selected)):
        data['ktester_repair_rule'] = KTESTER_REPAIR_RULE
    return data


def stage_hash(c, stage, group=None):
    return canonical_hash(stage_inputs(c, stage, group))


def legacy_stage_hash(c, stage, group=None):
    """Recognize pre-migration state without silently blessing changed results."""
    return canonical_hash(stage_inputs(c, stage, group, legacy=True))


def earlier_stage_hashes(c, stage, *, control=False):
    """The hashes a survive, cover or report stage completed with while screen
    was a stage of its own (up to LAST_SCREEN_COMMIT) and, with `control`, while
    control measured t as a stage of its own as well (up to LAST_CONTROL_COMMIT).

    Only readers of finished experiments use them (a policy baseline), together
    with the evidence those stages left (state/screen.json, results/control).
    Such a stage had no population rule and no followed rule (its populations
    were screened at t), and no anchor rule before control was removed. Its
    configuration could hold a screen section (now population, and
    screen.stable_runs with no replacement) and survival.control_failures,
    which a configuration can no longer write: the likely values are tried.
    """
    if HASH_ORDER.index(stage) < HASH_ORDER.index('survive'):
        raise ValueError('screen and control changed only the survive, cover and report hashes')
    data = {k: v for k, v in stage_inputs(c, stage).items() if k not in ('population_rule', 'followed_rule')}
    variants = [data]
    if 'population' in data:
        rest = {k: v for k, v in data.items() if k != 'population'}
        screen = data['population']
        variants += [{**rest, 'screen': {**screen, **({'stable_runs': n} if n else {})}} for n in (None, 1, 2, 3, 4, 5)]
    if control:
        variants = [{k: v for k, v in d.items() if k != 'anchor_rule'} for d in variants]
        variants += [{**d, 'survival': {**d.get('survival', {}), 'control_failures': value}}
                     for d in list(variants) for value in ('stop', 'exclude')]
    return {canonical_hash(v) for v in variants}


def execution_groups(config, frozen):
    """Filter old screen artifacts without changing their selection evidence."""
    excluded = {g['name'] for g in config['dev']['groups'] if not g.get('frozen', True)}
    return {g: rows for g, rows in frozen.items() if g not in excluded}


def derived_source(config, group):
    groups = {g['name']: g for g in config['dev']['groups']}
    source = groups.get(group, {}).get('derive_from')
    return source if source and groups[source].get('frozen', True) else None
