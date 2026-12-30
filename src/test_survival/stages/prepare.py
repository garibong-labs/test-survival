from concurrent.futures import ThreadPoolExecutor

from ..adapters.java_maven import JavaMavenAdapter
from ..io import read_csv, read_json, write_json, write_csv, atomic_text, now
from ..pipeline import log
from ..config import range_fingerprint
from ..rules.commits import date_and_subject, skip_reason
from ..tool_source import verify as verify_tools


def run(exp, config):
    # Stop before any work when an author tool's checkout is not the configured source.
    verify_tools(exp, config)
    adapter = JavaMavenAdapter(exp, config)
    prior = read_json(exp/'results/anchor.json', {})
    anchor_sha = adapter.git('rev-parse', config['anchor']+'^{commit}')
    resolution_hash = range_fingerprint(config)
    resolution = read_json(exp/'state/resolved-range.json', {})
    saved_end = resolution.get('end') if resolution.get('config_hash') == resolution_hash else None
    end = config['range']['end'] or saved_end or adapter.git('rev-parse', config['range']['branch'])
    end = adapter.git('rev-parse', end+'^{commit}')
    first_parents = adapter.git('rev-list', '--first-parent', end).splitlines()
    if anchor_sha not in first_parents:
        descendants = set(adapter.git('rev-list', '--ancestry-path', anchor_sha+'..'+end).splitlines())
        containing = next((sha for sha in reversed(first_parents) if sha in descendants), None)
        message = 'anchor is not on the range endpoint first-parent history'
        if containing:
            module = config['project']['module'].removeprefix('./').rstrip('/')
            identical = not adapter.git('diff', '--no-ext-diff', '--no-renames', '--name-only', anchor_sha, containing, '--', module or '.')
            message += f'; first first-parent commit containing anchor: {containing}; module tree identical to anchor: {"yes" if identical else "no"}; set anchor to {containing}'
        else:
            message += '; no first-parent commit at this endpoint contains the anchor'
        raise RuntimeError(message)
    write_json(exp/'state/resolved-range.json', {'config_hash':resolution_hash, 'end':end})
    shas = adapter.git('rev-list', '--first-parent', '--reverse', anchor_sha+'..'+end).splitlines()
    if config['range']['limit'] is not None:
        shas = shas[:config['range']['limit']]
    anchor = dict(tag=config['anchor'], sha=anchor_sha, origin_master=end, n=len(shas), started=prior.get('started', now()),
                  date=adapter.git('show','-s','--format=%cI',anchor_sha), deviations=[], key_check='KEY_MISSING', dev_unmapped_excluded=0)
    # No generation is needed for prepare. Credential presence is probed without returning its value.
    from ..model.credentials import key_available
    if key_available(config['model']):
        anchor['key_check'] = 'KEY_OK (value never logged)'
    for g in config['generators']:
        if g['method'] == 'ktester':
            import subprocess
            anchor['ktester_base'] = subprocess.check_output(['git','-C',g['tool_path'],'rev-parse','HEAD'], text=True).strip()
            break
    write_json(exp/'results/anchor.json', anchor)
    commits, touches = [], {}
    module = config['project']['module']
    module = '' if module == '.' else module.removeprefix('./').rstrip('/')
    prefix = module+'/' if module else ''
    for index, sha in enumerate(shas, 1):
        paths = adapter.git('diff','--no-renames','--name-only',sha+'^1',sha).splitlines()
        touches[str(index)] = paths
        date, subject = date_and_subject(adapter.git('show','-s','--format=%cI%n%s',sha))
        commits.append(dict(index=index, sha=sha, date=date, subject=subject,
                            **{'changes-src-main': 'yes' if any(p.startswith(prefix+'src/main/java/') for p in paths) else 'no',
                               'changes-pom': 'yes' if prefix+'pom.xml' in paths else 'no'}))
    write_csv(exp/'results/commits.csv',commits,['index','sha','date','subject','changes-src-main','changes-pom'])
    write_json(exp/'results/commit-paths.json', touches)
    anchor_build = adapter.build(0, anchor_sha)['build']
    log(exp, f'prepare: anchor build {anchor_build}', config)
    if anchor_build != 'ok':
        raise RuntimeError('Anchor build failed')
    imported = read_json(exp/'state/import.json', {})
    from ..dev_results import imported_baseline, check_unmapped_audit, refresh_unmapped_metadata
    if imported.get('dev-baseline'):
        check_unmapped_audit(exp, imported['dev-baseline'])
    elif not imported_baseline(exp, config):
        baseline = adapter.baseline()
        from ..rules.dev_denominator import ran
        log(exp, f'prepare: the build ran {sum(ran(r) for r in baseline)} developer methods', config)
    if config['dev'].get('discovery', 'source') == 'build':
        discovery = read_json(exp/'results/dev-build-discovery.json', {})
        if not discovery.get('complete') or discovery.get('sha') != anchor_sha:
            raise RuntimeError('Imported baseline lacks successful build discovery at this anchor; prepare a build-discovered baseline first')
        saved_anchor = read_json(exp/'results/anchor.json')
        saved_anchor['dev_build_discovery'] = discovery
        write_json(exp/'results/anchor.json', saved_anchor)
    note = refresh_unmapped_metadata(exp)
    if note:
        log(exp, 'prepare: '+note, config)
    adapter.setup_runner()
    summary = f'{len(commits)} commits; anchor {anchor_sha}'
    range_state = exp/'state/range-builds.json'
    if read_json(range_state, {}).get('status') == 'deferred':
        # An older plan may have left a summary for a different range.
        (exp/'results/commits-check.md').unlink(missing_ok=True)
        summary += '; anchor prepared'
    else:
        build_range(exp, config, adapter, commits, touches)
        range_state.unlink(missing_ok=True)
        summary += '; builds recorded'
    return summary + ('; '+note if note else '')


def build_range(exp, config, adapter, commits, touches, *, phase='prepare'):
    def build(row):
        index, sha = int(row['index']), row['sha']
        reason = skip_reason(touches[str(index)], config['project']['module'], config['range']['skip_untouched'])
        if reason:
            result = dict(index=index, sha=sha, build='skipped-untouched', attempts=[], reason=reason)
            write_json(exp/f'results/builds/{index}.json', result)
        else:
            result = adapter.build(index, sha)
        log(exp, f'{phase}: build {index}/{len(commits)} {result["build"]}', config)
        return result

    with ThreadPoolExecutor(max_workers=config['runner']['workers']['build']) as pool:
        builds = list(pool.map(build, commits))
    atomic_text(exp/'results/commits-check.md', '# Complete range build check\n\n'+f'{len(commits)} first-parent commits; {sum(r["build"]=="ok" for r in builds)} built successfully. Build failures carry forward survival and are excluded from evaluation.\n')


def finish_deferred_builds(exp, config):
    """Consume the saved plan under the run lock, without reopening prepare."""
    path = exp/'state/range-builds.json'
    if not path.exists():
        return
    state = dict(status='running', started=now())
    write_json(path, state)
    try:
        log(exp, 'range-builds: starting deferred range builds', config)
        commits = read_csv(exp/'results/commits.csv')
        touches = read_json(exp/'results/commit-paths.json')
        adapter = JavaMavenAdapter(exp, config)
        adapter.setup_runner()
        build_range(exp, config, adapter, commits, touches, phase='range-builds')
    except BaseException as exc:
        error = exp/'state/range-builds-error.txt'
        atomic_text(error, f'{type(exc).__name__}: {exc}\n')
        write_json(path, {**state, 'status': 'failed', 'finished': now()})
        log(exp, f'range-builds: failed ({type(exc).__name__}); see {error}', config, refresh=True)
        raise
    path.unlink()
    log(exp, 'range-builds: completed deferred range builds')
