"""Read-only baseline access, including pre-framework evidence."""
from ..denominators import frozen_population, passing_at_t, PASSING_AT_T
from pathlib import Path
from shlex import quote
import subprocess

from ..config import ConfigError, as_written, earlier_stage_hashes, load, stage_hash, test_jvm_tiers, validate
from ..io import result_exists, read_csv, read_json
from .config import merge


def require_range_builds(directory):
    if (directory/'state/range-builds.json').is_file():
        raise ConfigError(f'Deferred range builds must finish first. Run `survival run {quote(str(directory))}` before retrying policy.')


class Baseline:
    def __init__(self, exp, config):
        self.exp = Path(exp).resolve()
        require_range_builds(self.exp)
        self.options = config.get('policies')
        if not self.options:
            raise ConfigError('policies: configuration required')
        repo = Path(config['project']['repo']).expanduser().resolve()
        self.path = self.resolve(self.options['baseline'], repo)
        self.guard(self.exp)
        require_range_builds(self.path)
        # Reject symlinked output trees, including links buried in resumed jobs.
        if self.exp.exists():
            for path in self.exp.rglob('*'):
                if path.is_symlink():
                    self.guard(path)
        source = self.path/'experiment.yaml'
        if not source.exists():
            fallback = self.options['baseline_config']
            if not fallback:
                raise ConfigError('Pre-framework baseline requires policies.baseline_config')
            source = self.resolve(fallback, repo)
        self.config = load(source)
        if (config['coverage'].get('universe') == 'production'
                and self.config['coverage'].get('universe') != 'production'):
            raise ConfigError('Production policy coverage requires a production coverage baseline')
        if (self.config['coverage'].get('universe') == 'production'
                and read_json(self.path/'results/final-summary.json', {}).get('coverage_scope') != 'production'):
            raise ConfigError('Baseline must have completed its production coverage report')
        # Segments before a regeneration copy the baseline's rows, so a policy
        # measures its own under the JIT profile the baseline was measured under.
        measured = read_json(self.path/'results/baseline-batches/0.json', {}).get('test_jvm_tiers', 'default')
        if measured != test_jvm_tiers():
            raise ConfigError(f'Baseline was measured with SURVIVAL_JVM_TEST_TIERS={measured}; run its policies with the same value')
        self.repo = Path(self.config['project']['repo']).expanduser().resolve()
        self.groups = self.options['groups']
        # Segment 1 is the baseline's groups: their methods passing at t. A
        # baseline finished while screen was a stage of its own (accepted
        # below) has no such record: its groups are its screened populations.
        followed = passing_at_t(self.path, self.config)
        if followed is None and (self.path/PASSING_AT_T).exists():
            raise ConfigError('Baseline survival counts are of another frozen population; run the baseline through survive, cover and report')
        self.frozen = followed or frozen_population(self.path, self.config)
        if self.frozen is None or set(self.groups) - self.frozen.keys():
            raise ConfigError('policies.groups must be frozen-denominators.json keys')
        self.commits = read_csv(self.path/'results/commits.csv')
        self.curves = read_csv(self.path/'results/survival.csv')
        self.anchor = read_json(self.path/'results/anchor.json')
        self.scope = read_json(self.path/'population/scope.json')
        expected = [0, *[int(r['index']) for r in self.commits]]
        if [int(r['index']) for r in self.curves] != expected:
            raise ConfigError('Baseline survival.csv is incomplete or out of order')
        if not (self.path/'results/changed-lines.csv').exists():
            raise ConfigError('Baseline must have completed coverage and reporting')
        for g in self.groups:
            if g+'_broken' not in self.curves[0]:
                raise ConfigError('Baseline was measured under the removed cumulative survival rule (last supported by '
                                  'tool commit b1174d6); run the baseline again with this tool: '+g)
        # Survival measured again while cover is still pending leaves the old
        # coverage on disk: it counted only methods alive under the removed rule.
        cover = read_json(self.path/'state/cover.json')
        current = {stage_hash(self.config, 'cover')}
        # A baseline finished while screen (and before that control) was a
        # stage of its own has the cover hash of that time; its survival and
        # coverage rules are the current ones, its populations the screened ones.
        if read_json(self.path/'state/screen.json', {}).get('status') == 'completed':
            control = (any(result_exists(p) for p in (self.path/'results/control').glob('0-*.json'))
                       and not any(result_exists(p) for p in (self.path/'results/raw').glob('0-*.json')))
            current |= earlier_stage_hashes(self.config, 'cover', control=control)
        if cover is not None and (cover.get('status') != 'completed' or cover.get('config_hash') not in current):
            raise ConfigError('Baseline coverage is not current for its survival results; run the baseline through cover and report first')
        changed = read_csv(self.path/'results/changed-lines.csv')
        for g in self.groups:
            if changed and not any(name.endswith('_'+g+'_covered_passing') for name in changed[0]):
                raise ConfigError('Baseline coverage was measured under the removed cumulative survival rule (last supported by '
                                  'tool commit b1174d6); run the baseline through cover and report again with this tool: '+g)
            # Every member is judged at t (#0). A member of a screened
            # population passes or is broken there; a group that is its
            # methods passing at t has none broken (alive is the denominator).
            zero = self.curves[0]
            if (int(zero[g+'_alive']) + int(zero[g+'_broken']) != len(self.frozen[g])
                    or int(zero.get(g+'_recovered') or 0) or (followed and int(zero[g+'_broken']))):
                raise ConfigError('Baseline index zero differs from frozen denominator: '+g)
        self.dev = {g['name']: g for g in self.config['dev']['groups']}
        configured = self.dev.keys() | {g['name'] for g in self.config['generators']}
        if set(self.groups) - configured:
            raise ConfigError('baseline_config lacks settings for selected groups')
        if set(self.options['generator_overrides']) - {g['name'] for g in self.config['generators']}:
            raise ConfigError('generator_overrides contains a non-generator group')
        settings = as_written(self.config, include_defaults=True)
        written = as_written(self.config)
        # New optional discovery/bound defaults must not invalidate completed
        # policy pools whose baseline configuration predates these settings.
        if 'discovery' not in written.get('dev', {}): settings['dev'].pop('discovery', None)
        if 'max_dev_scope' not in written.get('scope', {}): settings['scope'].pop('max_dev_scope', None)
        settings.pop('policies', None)
        settings['dev'].pop('denominator', None)
        settings['generators'] = [merge(g, self.options['generator_overrides'].get(g['name'], {})) for g in settings['generators']]
        settings['survival']['selection'] = config['survival'].get('selection', 'all')
        if settings['survival']['selection'] == 'affected': settings['survival']['execution'] = 'batch'
        self.execution_config = validate(settings)
        self.execution_config.keep_work = getattr(config, 'keep_work', False)
        self.execution_config['runner']['workers'] = dict(config['runner']['workers'])
        # Internal execution constraint, propagated through generator config copies.
        self.execution_config['runner']['policy_read_only'] = [str(self.path)]
        skip_file = self.path/'results/skipped-commits.csv'
        if skip_file.exists():
            self.skipped = {int(r['index']): r['reason'] for r in read_csv(skip_file)}
        else:
            # Missing metadata is only safe when the complete raw grid is present.
            missing = [(r['index'], g) for r in self.commits for g in self.groups if not result_exists(self.raw_path(int(r['index']), g))]
            if missing:
                raise ConfigError(f'Baseline lacks skip metadata and raw records: {missing[:5]}')
            self.skipped = {}
        self.by_index = {int(r['index']): r for r in self.curves}

    @staticmethod
    def resolve(value, repo):
        path = Path(value).expanduser()
        return (path if path.is_absolute() else repo/path).resolve()

    def guard(self, path):
        if Path(path).resolve().is_relative_to(self.path) or self.path.is_relative_to(Path(path).resolve()):
            raise ConfigError('Policy writes cannot land inside the read-only baseline: '+str(path))
        return Path(path)

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], text=True).strip()

    def raw_path(self, index, group):
        # A baseline measured while control was a stage of its own keeps its
        # anchor record (index 0) in results/control.
        for folder in ('raw-derived', 'raw', *(('control',) if index == 0 else ())):
            path = self.path/f'results/{folder}/{index}-{group}.json'
            if result_exists(path):
                return path
        return self.path/f'results/raw/{index}-{group}.json'

    def raw(self, index, group):
        result = read_json(self.raw_path(index, group))
        if result is None:
            raise ConfigError(f'Missing baseline raw record: {index}/{group}')
        return result

    def evaluable(self, index):
        if index in self.skipped or self.by_index[index]['evaluated'] != 'yes':
            return False
        return read_json(self.path/f'results/builds/{index}.json', {}).get('build', 'ok') == 'ok'

    def commit_paths(self):
        saved = read_json(self.path/'results/commit-paths.json')
        if saved is not None:
            return saved
        return {r['index']: self.git('diff', '--no-renames', '--name-only', r['sha']+'^1', r['sha']).splitlines() for r in self.commits}
