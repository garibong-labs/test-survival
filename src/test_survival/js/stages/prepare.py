"""prepare for JavaScript: resolve the range, install and build every commit, freeze t's tests."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import shutil

from ...config import range_fingerprint
from ...io import atomic_text, now, read_json, write_csv, write_json
from ...pipeline import log
from ...rules.commits import date_and_subject
from ...tool_source import verify as verify_tools
from ..common import adapter as make_adapter, is_dependency_path, is_source_path, rewrite_imports, skip_reason
from ..common import dev_test_files


def resolve_range(exp, config, git):
    anchor_sha = git('rev-parse', config['anchor']+'^{commit}')
    resolution_hash = range_fingerprint(config)
    resolution = read_json(exp/'state/resolved-range.json', {})
    saved_end = resolution.get('end') if resolution.get('config_hash') == resolution_hash else None
    end = git('rev-parse', (config['range']['end'] or saved_end or config['range']['branch'])+'^{commit}')
    if anchor_sha not in git('rev-list', '--first-parent', end).splitlines():
        raise RuntimeError('anchor is not on the range endpoint first-parent history')
    write_json(exp/'state/resolved-range.json', {'config_hash': resolution_hash, 'end': end})
    shas = git('rev-list', '--first-parent', '--reverse', anchor_sha+'..'+end).splitlines()
    if config['range']['limit'] is not None:
        shas = shas[:config['range']['limit']]
    return anchor_sha, end, shas


def freeze_dev_tests(exp, config, adapter, sha):
    """Copy t's test folder once, with the configured import rewrites applied.

    A node_modules folder in it is not copied as the checkout has it, since an
    install may have filled it. What the commit of t itself keeps in such a
    folder (modules the tests load, which no install makes) is taken from the
    repository. The record names the kept modules that will not be placed,
    because test-survival links a dependency of t or the package under their name.
    """
    js = config['javascript']
    source = adapter.root(0)/js['test_dir']
    target = exp/'dev/js-tests-t'
    if not source.is_dir():
        raise RuntimeError(f'javascript.test_dir {js["test_dir"]} does not exist at the anchor')
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target, symlinks=True, ignore=shutil.ignore_patterns('node_modules'))
    modules = adapter.copy_kept_modules(sha, js['test_dir'], target)
    # A kept module that test-survival links another under the name of is not placed (see link_modules, clear_names).
    name = adapter.package_name(adapter.root(0))
    replaced = adapter.kept_names(target, [*adapter.linkable(name, [adapter.root(0)/'node_modules']), name]) if modules else []
    rewrites = {}
    digest = hashlib.sha256()
    for path in sorted(p for p in target.rglob('*') if p.is_file()):
        relative = path.relative_to(target).as_posix()
        # Not in a module the folder keeps: a specifier there is not one of a test.
        if (path.suffix in ('.js', '.mjs', '.cjs', '.ts', '.mts', '.cts') and js['import_rewrite']
                and 'node_modules' not in path.relative_to(target).parts):
            text, count = rewrite_imports(path.read_text(), js['import_rewrite'])
            if count:
                path.write_text(text)
                rewrites[relative] = count
        digest.update(relative.encode()+b'\0'+path.read_bytes()+b'\0')
    package = json.loads((adapter.root(0)/'package.json').read_text())
    files = dev_test_files(exp, config)
    record = dict(sha256=digest.hexdigest(), module_type=package.get('type', 'commonjs'), files=files,
                  rewrites=rewrites, import_rewrite=dict(js['import_rewrite']), modules=modules, replaced=replaced, frozen=now())
    write_json(exp/'dev/js-tests-t.json', record)
    if not files:
        raise RuntimeError(f'No developer test files match javascript.test_pattern {js["test_pattern"]} at the anchor')
    return record


def run(exp, config):
    # Stop before any work when an author tool's checkout is not the configured source.
    verify_tools(exp, config)
    adapter = make_adapter(exp, config)
    prior = read_json(exp/'results/anchor.json', {})
    anchor_sha, end, shas = resolve_range(exp, config, adapter.git)
    anchor = dict(tag=config['anchor'], sha=anchor_sha, origin_master=end, n=len(shas), started=prior.get('started', now()),
                  date=adapter.git('show', '-s', '--format=%cI', anchor_sha), deviations=[], key_check='KEY_MISSING',
                  dev_unmapped_excluded=0, language='javascript', node=adapter.node_version())
    from ...model.credentials import key_available
    if key_available(config['model']):
        anchor['key_check'] = 'KEY_OK (value never logged)'
    write_json(exp/'results/anchor.json', anchor)
    commits, touches = [], {}
    for index, sha in enumerate(shas, 1):
        paths = adapter.git('diff', '--no-renames', '--name-only', sha+'^1', sha).splitlines()
        touches[str(index)] = paths
        date, subject = date_and_subject(adapter.git('show', '-s', '--format=%cI%n%s', sha))
        commits.append({'index': index, 'sha': sha, 'date': date, 'subject': subject,
                        'changes-src-main': 'yes' if any(is_source_path(config, p) for p in paths) else 'no',
                        'changes-pom': 'yes' if any(is_dependency_path(config, p) for p in paths) else 'no'})
    write_csv(exp/'results/commits.csv', commits, ['index', 'sha', 'date', 'subject', 'changes-src-main', 'changes-pom'])
    write_json(exp/'results/commit-paths.json', touches)
    adapter.runtime()
    anchor_build = adapter.build(0, anchor_sha)
    log(exp, f'prepare: anchor build {anchor_build["build"]}', config)
    if anchor_build['build'] != 'ok':
        raise RuntimeError('Anchor build failed; see results/builds/0.json')
    frozen = freeze_dev_tests(exp, config, adapter, anchor_sha)
    kept = f', with {len(frozen["modules"])} files of the node_modules their folder keeps' if frozen['modules'] else ''
    log(exp, f'prepare: froze {len(frozen["files"])} developer test files of t{kept}', config)
    if frozen['replaced']:
        log(exp, 'prepare: what the test folder keeps under the name of a dependency of t or of the package is not placed: '
            + ', '.join(frozen['replaced']), config)

    def build(row):
        index, sha = int(row['index']), row['sha']
        reason = skip_reason(config, touches[str(index)])
        if reason:
            result = dict(index=index, sha=sha, build='skipped-untouched', attempts=[], reason=reason)
            write_json(exp/f'results/builds/{index}.json', result)
        else:
            result = adapter.build(index, sha)
        log(exp, f'prepare: build {index}/{len(commits)} {result["build"]}', config)
        return result

    with ThreadPoolExecutor(max_workers=config['runner']['workers']['build']) as pool:
        builds = list(pool.map(build, commits))
    ok = sum(r['build'] == 'ok' for r in builds)
    skipped = sum(r['build'] == 'skipped-untouched' for r in builds)
    atomic_text(exp/'results/commits-check.md', '# Complete range build check\n\n'
                f'{len(commits)} first-parent commits; {ok} built successfully; {skipped} skipped as untouched. '
                'Build failures carry forward survival and are excluded from evaluation.\n')
    return f'{len(commits)} commits; anchor {anchor_sha}; {ok} builds ok, {skipped} skipped'
