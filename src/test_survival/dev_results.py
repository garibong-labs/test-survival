"""Portable, checksummed developer measurements for repeated experiments."""
import csv
from functools import lru_cache
import hashlib
from pathlib import Path
import re
import shutil

import yaml

from .denominators import frozen_population, passing_at_t, PASSING_AT_T
from .config import FOLLOWED_RULE, survival_inputs, MISSING, ConfigError, UniqueLoader, canonical_hash, runner_inputs, validate, execution_groups
from .io import compressed_result, logical_glob, open_result, resolve_path, result_exists, result_hash, now, read_csv, read_json, write_json
from .pipeline import PipelineError, invalidate
from .progress_evidence import FileMemo
from .rules.dev_denominator import denominator_file, unmapped_note


UNMAPPED_AUDIT = 'dev/dev-unmapped-excluded.csv'
# Records measured under the removed cumulative rule skip methods after their
# first failure, so they cannot stand in for per-commit observations.
SURVIVAL_RULE = 'per-commit'
OLD_RULE = ('measured under the removed cumulative survival rule (last supported by tool commit b1174d6); '
            'measure the source again with this tool')
MEASURED = ('raw', 'raw-derived', 'coverage', 'raw-coverage')


def check_source_rule(source, name, relatives, plan, wanted, batch=False):
    """Refuse per-commit records of a group measured under the cumulative rule.

    Survival and coverage are checked separately: a source whose survival was
    measured again can still hold coverage of the methods that had not failed yet.
    """
    measured = [r for r in relatives if Path(r).parts[1] in MEASURED]
    if not measured:
        return
    curves = source/'results/survival.csv'
    if result_exists(curves):
        rows = read_csv(curves)
        if rows and name+'_broken' not in rows[0]:
            raise PipelineError(f'dev-results refused: {name} in {source} was {OLD_RULE}')
    for relative in measured:
        if Path(relative).parts[1] in ('raw', 'raw-derived') and relative.endswith('.json'):
            if any(m.get('state') == 'dead' for m in (read_json(plan[relative], {}) or {}).get('methods', [])):
                raise PipelineError(f'dev-results refused: {name} in {source} was {OLD_RULE}')
    coverage = [r for r in measured if Path(r).parts[1] in ('coverage', 'raw-coverage')]
    if coverage:
        state = read_json(source/'state/cover.json')
        if state is not None and state.get('status') != 'completed':
            raise PipelineError(f'dev-results refused: coverage of {name} in {source} is not current for its survival results; '
                                'run the source through cover first')
        # A group's coverage is of its methods passing at t. A source aggregated
        # before that rule counted the lines of every frozen method, which is
        # the same coverage only when every one of them passes at t.
        anchor = next((r for r in relatives if Path(r).parts[1] in ('raw', 'raw-derived', 'control')
                       and Path(r).name == f'0-{name}.json'), None)
        followed = wanted
        if anchor is not None:
            followed = {m['id'] for m in (read_json(plan[anchor], {}) or {}).get('methods', []) if m.get('state') == 'pass'} & wanted
            if followed != wanted and set((read_json(source/PASSING_AT_T) or {}).get(name, wanted)) != followed:
                raise PipelineError(f'dev-results refused: coverage of {name} in {source} counts methods that do not pass at t; '
                                    'run the source through survive, cover and report again with this tool')
        # A legacy coverage run executes the group; a batch projection keeps
        # every frozen method of its measurement.
        wanted = wanted if batch else followed
        for relative in coverage:
            if Path(relative).parts[1] == 'raw-coverage' and relative.endswith('.json'):
                record = read_json(plan[relative], {}) or {}
                if record.get('status') == 'evaluated' and {m.get('id') for m in record.get('methods', [])} != wanted:
                    raise PipelineError(f'dev-results refused: coverage of {name} in {source} was not measured on every method '
                                        f'of the group ({relative}); run the source through cover again with this tool')
            elif batch and relative.endswith('-lines.csv'):
                # Batch line maps of the cumulative rule have no passing-only column.
                # A source without survival.csv whose methods all passed shows no other sign.
                with open_result(plan[relative], newline='', encoding='utf-8') as stream:
                    header = next(csv.reader(stream), [])
                if 'covered_passing' not in header:
                    raise PipelineError(f'dev-results refused: {name} in {source} was {OLD_RULE} ({relative} has no covered_passing column)')


def refresh_unmapped_metadata(exp):
    """Keep disclosures current even when an import reuses completed prepare."""
    anchor = read_json(exp/'results/anchor.json')
    if anchor is None:
        return ''
    old_note = unmapped_note(anchor.get('dev_unmapped_excluded', 0))
    path = exp/UNMAPPED_AUDIT
    anchor['dev_unmapped_excluded'] = len(read_csv(path)) if path.exists() else 0
    note = unmapped_note(anchor['dev_unmapped_excluded'])
    anchor['deviations'] = [value for value in anchor.get('deviations', []) if value != old_note and value != note]
    if note:
        anchor['deviations'].append(note)
    write_json(exp/'results/anchor.json', anchor)
    return note


def check_unmapped_audit(exp, record):
    if UNMAPPED_AUDIT in record['files']:
        require_record(exp, record, UNMAPPED_AUDIT)
    elif (exp/UNMAPPED_AUDIT).exists():
        raise PipelineError('Imported baseline has an unrecorded exclusion audit; reimport the baseline')


@lru_cache(maxsize=16384)
def _file_hash(path, device, inode, size, mtime_ns, ctime_ns, logical=False):
    return result_hash(path) if logical else hashlib.sha256(path.read_bytes()).hexdigest()


def file_hash(path):
    """Reuse digests only while the file identity and change metadata match."""
    logical = compressed_result(path)
    path = (resolve_path(path) if logical else Path(path)).resolve()
    stat = path.stat()
    return _file_hash(path, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, logical)


def load_provenance(exp):
    return read_json(exp/'state/import.json', {}).get('dev-results', {})


def archived_config(source):
    """Ignore obsolete generation/report options, but validate measurement inputs."""
    try:
        raw = yaml.load((source/'experiment.yaml').read_text(), Loader=UniqueLoader)
        selected = {k: raw[k] for k in ('project', 'runner', 'survival', 'coverage', 'dev') if k in raw}
        selected.update(name='dev-results-source', anchor=raw.get('anchor', 'archived'))
        selected['range'] = {'skip_untouched': raw.get('range', {}).get('skip_untouched', 'none')}
        # This removed option controlled cache use, not measured outcomes.
        if 'survival' in selected:
            selected['survival'] = {k: v for k, v in selected['survival'].items() if k != 'dev_cache'}
        return validate(selected)
    except yaml.YAMLError as exc:
        raise PipelineError('dev-results source compatibility configuration is invalid YAML') from exc
    except (ConfigError, AttributeError, TypeError) as exc:
        raise PipelineError(f'dev-results source compatibility configuration is invalid: {exc}') from exc


def tree_hash(root):
    if not root.is_dir():
        raise PipelineError(f'dev-results requires the frozen test tree: {root}')
    return canonical_hash({str(p.relative_to(root)): file_hash(p)
                           for p in sorted(root.rglob('*')) if p.is_file()})


def resolved_scope(classes):
    """Only the resolved instrumentation boundary affects batch line evidence."""
    if not isinstance(classes, list) or any(not isinstance(row, dict) or
            any(not isinstance(row.get(key), str) or not row[key] for key in ('class', 'file')) for row in classes):
        raise PipelineError('dev-results requires a resolved coverage scope; run through --until scope before importing batch results')
    pairs = sorted({(row['class'], row['file']) for row in classes})
    return [{'class': name, 'file': file} for name, file in pairs]


def check_imported_scope(exp, config, classes):
    """Scope can be reselected after import; check before reusing denominators."""
    record = load_provenance(exp)
    if record and config['survival'].get('execution') == 'batch':
        if resolved_scope(classes) != record['compatibility'].get('resolved_scope'):
            raise PipelineError(f'dev-results refused: resolved coverage scope differs{DETACH}')


def identity(exp, config):
    anchor = read_json(exp/'results/anchor.json', {})
    commits_path = exp/'results/commits.csv'
    if not anchor.get('sha') or not commits_path.exists():
        raise PipelineError(f'dev-results requires prepared anchor and commits: {exp}')
    commits = read_csv(commits_path)
    if any(not row.get('sha') or row.get('index') != str(i) for i, row in enumerate(commits, 1)):
        raise PipelineError(f'dev-results requires an indexed commit sha sequence: {commits_path}')
    result = dict(project_repo=str(Path(config['project']['repo']).resolve()), anchor_sha=anchor['sha'],
                commit_shas=[row['sha'] for row in commits], skip_untouched=config['range']['skip_untouched'],
                dev_tree_sha256=tree_hash(exp/'dev/src-test-t'),
                measurement_settings=dict(project={k: v for k, v in config['project'].items() if k != 'repo'},
                                          runner=runner_inputs(config['runner']), survival=survival_inputs(config),
                                          stable_runs=config['dev']['stable_runs'], unmapped=config['dev']['unmapped'], discovery=config['dev'].get('discovery', 'source'),
                                          coverage=config['coverage']))
    if config['survival'].get('execution') == 'batch':
        result['resolved_scope'] = resolved_scope(read_json(exp/'population/scope.json', {}).get('classes'))
    return result


DETACH = '; remove the dev-results entry from state/import.json to measure these groups afresh'


def _divergence(actual, expected, prefix=''):
    """Dotted path of the first differing leaf, so refusals name the setting."""
    if isinstance(actual, dict) and isinstance(expected, dict):
        for key in sorted(set(actual) | set(expected), key=str):
            if actual.get(key, MISSING) != expected.get(key, MISSING):
                return _divergence(actual.get(key), expected.get(key), f'{prefix}{key}.')
    return prefix.rstrip('.')


def check_identity(actual, expected, *, advice=''):
    # Manifests written before dev.unmapped used the default error policy. A
    # source measured with the removed `survival.control_failures: exclude`
    # surveyed fewer methods than it froze and is refused.
    actual = {**actual, 'measurement_settings': {'unmapped': 'error', 'discovery': 'source', 'control_failures': 'stop', **actual.get('measurement_settings', {})}}
    expected = {**expected, 'measurement_settings': {'unmapped': 'error', 'discovery': 'source', 'control_failures': 'stop', **expected.get('measurement_settings', {})}}
    labels = dict(project_repo='project repo', anchor_sha='anchor sha', commit_shas='commit sha sequence',
                  skip_untouched='skip_untouched', dev_tree_sha256='dev/src-test-t tree hash',
                  measurement_settings='result-affecting measurement settings', resolved_scope='resolved coverage scope')
    for key, label in labels.items():
        if actual.get(key) != expected.get(key):
            detail = _divergence(actual.get(key), expected.get(key)) if key == 'measurement_settings' else ''
            raise PipelineError(f'dev-results refused: {label}{f" ({detail})" if detail else ""} differs{advice}')


def import_results(exp, source, config):
    """Preflight all compatibility checks and files before copying any evidence."""
    from .stages.survive import raw_folder
    source_config = archived_config(source)
    source_provenance = load_provenance(source)
    source_identity = identity(source, source_config)
    check_identity(identity(exp, config), source_identity)
    # Import invalidates scope summaries. Preserve the destination boundary that
    # just passed compatibility, including ranked skips, without remeasurement.
    scope_selection = dict(config=config['scope'], population=read_json(exp/'population/scope.json', {}),
                           selection=read_json(exp/'results/scope-selection.json', {}))
    source_groups = {g['name']: (i, g) for i, g in enumerate(source_config['dev']['groups'])}
    matched = [(i, g) for i, g in enumerate(config['dev']['groups']) if g['name'] in source_groups
               and g['denominator'] == source_groups[g['name']][1]['denominator']]
    if not matched:
        raise PipelineError('dev-results: no Dev groups have matching names and denominator rules')
    frozen = frozen_population(source, source_config, {})
    plan, groups = {}, {}
    last = len(source_identity['commit_shas'])
    if config['dev'].get('discovery', 'source') == 'build':
        discovery = 'results/dev-build-discovery.json'
        evidence = read_json(source/discovery, {})
        if not evidence.get('complete') or evidence.get('sha') != source_identity['anchor_sha']:
            raise PipelineError('dev-results: missing successful build discovery at the anchor')
        plan[discovery] = source/discovery
    # Shared baselines/sources are portable. Group-specific denominators must be
    # mapped by name, since the first group's filename is always dev-denominator.
    for path in sorted((source/'dev').rglob('*')):
        relative = str(path.relative_to(source))
        if path.is_file() and (relative == UNMAPPED_AUDIT or not path.name.endswith(('-denominator.csv', '-excluded.csv'))):
            plan[relative] = path
    for index, group in matched:
        name = group['name']
        source_index, old = source_groups[name]
        if name not in frozen:
            raise PipelineError(f'dev-results: missing frozen denominator for {name} in {source}')
        plan[denominator_file(group, index)] = source/denominator_file(old, source_index)
        excluded = source/f'dev/{name}-excluded.csv'
        if excluded.exists():
            plan[str(excluded.relative_to(source))] = excluded
        group_paths = []
        pattern = re.compile(r'(\d+)-'+re.escape(name)+r'(?:\.[^/]+|-lines\.csv)$')
        for folder in ('raw', 'raw-derived', 'coverage', 'raw-coverage', 'control'):
            # `control` holds the anchor record of a source measured while
            # control was a stage of its own (see below).
            for path in logical_glob(source/'results'/folder):
                found = pattern.fullmatch(path.name)
                # A record beyond the last commit is left over from a longer range:
                # no stage reads it, and the source cannot measure it again.
                if result_exists(path) and found and int(found.group(1)) <= last:
                    relative = str(path.relative_to(source))
                    plan[relative] = path
                    group_paths.append(relative)
        # Measured/derived is an execution choice. Reuse the same observations
        # even if the destination represents this denominator differently.
        source_folder = raw_folder(name, source_config, source_provenance)
        target_folder = raw_folder(name, config)
        if source_folder != target_folder:
            for position, relative in enumerate(group_paths):
                if relative.startswith(f'results/{source_folder}/'):
                    target = relative.replace(f'results/{source_folder}/', f'results/{target_folder}/', 1)
                    plan[target] = plan.pop(relative)
                    group_paths[position] = target
        check_source_rule(source, name, group_paths, plan, {m['id'] for m in frozen[name]},
                          batch=source_config['survival'].get('execution') == 'batch')
        anchor = f'results/{target_folder}/0-{name}.json'
        legacy = f'results/control/0-{name}.json'
        if legacy in plan:
            # The anchor t is index 0 of survive. Earlier sources measured it in
            # a control stage of its own, with the same verdicts and lines.
            position = group_paths.index(legacy)
            if anchor in plan:
                plan.pop(legacy); group_paths.pop(position)
            else:
                plan[anchor] = plan.pop(legacy); group_paths[position] = anchor
        if anchor not in plan:
            raise PipelineError(f'dev-results: missing anchor survival result (index 0) for {name} in {source}')
        groups[name] = dict(denominator=group['denominator'], frozen=frozen[name], files=group_paths, raw_folder=target_folder)
    for target, path in plan.items():
        if not result_exists(path):
            raise PipelineError(f'dev-results: missing source file {path}')
    hashes = {}
    for target, path in plan.items():
        destination = exp/target
        destination.parent.mkdir(parents=True, exist_ok=True)
        # Identical frozen source files need no rewrite. Their retained bytes
        # are still included in the manifest, just like copied baseline files.
        if not target.startswith('dev/src-test-t/'):
            physical = resolve_path(path)
            copied = destination.with_name(destination.name+'.gz') if physical.suffix == '.gz' and destination.suffix != '.gz' else destination
            shutil.copy2(physical, copied)
            alternate = destination if copied != destination else destination.with_name(destination.name+'.gz')
            alternate.unlink(missing_ok=True)
        hashes[target] = file_hash(destination)
    if UNMAPPED_AUDIT not in plan:
        (exp/UNMAPPED_AUDIT).unlink(missing_ok=True)
    refresh_unmapped_metadata(exp)
    destination_frozen = read_json(exp/'results/frozen-denominators.json', {})
    destination_frozen.update({name: record['frozen'] for name, record in groups.items()})
    write_json(exp/'results/frozen-denominators.json', destination_frozen)
    counts = read_json(exp/'results/denominators.json', {})
    counts.update({name: len(record['frozen']) for name, record in groups.items()})
    write_json(exp/'results/denominators.json', counts)
    # Baselines/populations feed scope selection and LLM subsampling/funnels.
    # Keep generated call evidence, but rebuild all dependent stage summaries.
    invalidate(exp, 'prepare')
    prepare_path = exp/'state/prepare.json'
    prepare = read_json(prepare_path, {})
    prepare['dev_baseline'] = dict(status='completed', source=str(source),
                                  source_hash=canonical_hash({p: h for p, h in hashes.items() if p.startswith('dev/')}))
    write_json(prepare_path, prepare)
    return dict(source=str(source), imported=now(), survival_rule=SURVIVAL_RULE, followed_rule=FOLLOWED_RULE, compatibility=source_identity, groups=groups, scope_selection=scope_selection,
                files=hashes, source_files={target: str(path.relative_to(source)) for target, path in plan.items()},
                source_sha256=canonical_hash(hashes))


def imported_groups(exp, config, stage=None, *, provenance=None):
    """Validate a saved import before bypassing measurement or cache fingerprints."""
    record = load_provenance(exp) if provenance is None else provenance
    if not record:
        return {}
    current = {g['name']: g for g in config['dev']['groups']}
    groups = {name: item for name, item in record['groups'].items() if name in current}
    if stage:
        groups = execution_groups(config, groups)
    if not groups:
        return {}
    check_identity(identity(exp, config), record['compatibility'], advice=DETACH)
    check_unmapped_audit(exp, record)
    frozen = frozen_population(exp, config, {})
    followed = passing_at_t(exp, config, {}) if stage == 'cover' else {}
    for name, item in groups.items():
        if current[name]['denominator'] != item['denominator']:
            raise PipelineError(f'dev-results refused: denominator rule changed for {name}')
        # Coverage imported before a group was its methods passing at t counts
        # the lines of every frozen method.
        if (name in followed and len(followed[name]) != len(item['frozen']) and record.get('followed_rule') != FOLLOWED_RULE
                and any(Path(path).parts[1] in ('raw-coverage', 'coverage') for path in item['files'])):
            raise PipelineError(f'dev-results refused: imported coverage of {name} counts methods that do not pass at t; '
                                f'run the source through survive, cover and report again with this tool and import it again{DETACH}')
        if stage and frozen.get(name) != item['frozen']:
            raise PipelineError(f'dev-results refused: frozen denominator changed for {name}; rerun generate')
        if stage:
            folders = {'survive': ('raw', 'raw-derived'),
                       'cover': ('raw-coverage', 'coverage')}[stage]
            for path in item['files']:
                if Path(path).parts[1] in folders:
                    if record.get('survival_rule') != SURVIVAL_RULE:
                        raise PipelineError(f'dev-results refused: imported records of {name} were {OLD_RULE}{DETACH}')
                    require_record(exp, record, path)
    return groups


def imported_for(exp, config, stage):
    """Provenance plus the validated imported groups a measurement stage may skip."""
    provenance = load_provenance(exp)
    return provenance, imported_groups(exp, config, stage, provenance=provenance)


def require_record(exp, provenance, relative):
    path = exp/relative
    expected = provenance['files'].get(relative)
    if not expected or not result_exists(path) or file_hash(path) != expected:
        raise PipelineError(f'dev-results refused: imported evidence missing or changed: {relative}')


def imported_record(exp, relative, *, sha=None, method_ids=None, provenance=None):
    provenance = provenance if provenance is not None else load_provenance(exp)
    require_record(exp, provenance, relative)
    record = read_json(exp/relative)
    if sha is not None and record.get('sha') != sha:
        raise PipelineError(f'dev-results refused: commit sha differs in {relative}')
    if method_ids is not None and {m['id'] for m in record.get('methods', [])} != set(method_ids):
        raise PipelineError(f'dev-results refused: method population differs in {relative}')
    return record


_imported_progress = FileMemo()


def imported_file_valid(exp, relative, files=None):
    """Read-only progress display may count imports despite old runner fingerprints."""
    if files is None:
        files = load_provenance(exp).get('files', {})
    expected = files.get(relative)
    path = exp/relative
    return bool(expected and _imported_progress.get(path, expected, lambda: result_exists(path) and file_hash(path) == expected))


def imported_baseline(exp, config):
    record = load_provenance(exp)
    if not record:
        return False
    check_identity(identity(exp, config), record['compatibility'], advice=DETACH)
    require_record(exp, record, 'dev/dev-methods-all.csv')
    check_unmapped_audit(exp, record)
    return True
