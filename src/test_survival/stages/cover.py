from ..denominators import followed_population, frozen_population, passing_at_t
from collections import defaultdict, Counter
from functools import lru_cache
import re

from ..adapters.java_maven import JavaMavenAdapter
from ..io import read_json,read_csv,write_json,write_csv,result_exists
from ..report import coverage_total
from ..pipeline import log
from ..work import release_checkout
from ..runner import measurement_session
from ..config import group_names, execution_groups
from ..rules.coverage import coordinates, usable_lines
from ..rules.commits import coverage_indices
from .survive import skipped_commits


def changed_lines(diff, module='.'):
    pre,post=defaultdict(set),defaultdict(set)
    module=module.removeprefix('./').rstrip('/')
    prefix='' if module in ['', '.'] else module+'/'
    old=new=None
    for line in diff.splitlines():
        if line.startswith('--- '):old=line[4:].removeprefix('a/').removeprefix(prefix)
        elif line.startswith('+++ '):new=line[4:].removeprefix('b/').removeprefix(prefix)
        elif line.startswith('@@ '):
            match=re.match(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@',line)
            if not match:raise ValueError('Malformed diff hunk')
            a,ac,b,bc=match.groups()
            if old!='/dev/null':pre[old].update(range(int(a),int(a)+int(ac if ac is not None else 1)))
            if new!='/dev/null':post[new].update(range(int(b),int(b)+int(bc if bc is not None else 1)))
    return {k:sorted(v) for k,v in pre.items()},{k:sorted(v) for k,v in post.items()}


def validate_index(exp, index, groups):
    """Check the durable line universe before releasing a completed index."""
    universes = []
    for group in groups:
        rows = read_csv(exp/f'results/coverage/{index}-{group}-lines.csv')
        universe = {(r['file'], int(r['line'])) for r in rows}
        if len(universe) != len(rows):
            raise RuntimeError('Duplicate coverage lines')
        universes.append(universe)
    if universes and any(u != universes[0] for u in universes):
        write_json(exp/'results/coverage-universe-mismatches.json', [index])
        raise RuntimeError('Executable line universes differ across groups')


def absent_projections(exp, config):
    """Indices whose batch line map is absent although the saved methods can build it.

    Batch survive publishes a line map at every evaluated index, and this stage
    only projects saved rows. A record that an earlier version read as
    unavailable (a verdict of not running without `lines`) has no line map;
    survive no longer measures it again, so the completed stage must be run
    again. No test is executed. This audit lives outside `stages/batch.py`,
    whose bytes are part of the measurement key.
    """
    from ..dev_results import imported_for
    from .survive import raw_folder
    provenance, imported = imported_for(exp, config, 'cover')
    frozen = frozen_population(exp, config)
    # The line map is of the methods passing at t (project_coverage): only
    # their lines have to be on record.
    members = {g: {t['id'] for t in rows} for g, rows in passing_at_t(exp, config, frozen).items()}
    commits = read_csv(exp/'results/commits.csv')
    skipped = skipped_commits(exp, config, commits)
    absent = []
    for index in sorted({0, *(int(r['index']) for r in commits)} - set(skipped)):
        # A failed build has no line map by definition, whatever an earlier
        # successful build at the index left behind.
        if index and read_json(exp/f'results/builds/{index}.json', {}).get('build') != 'ok':
            continue
        for g in group_names(config):
            if g in imported or result_exists(exp/f'results/coverage/{index}-{g}-lines.csv'):
                continue
            raw = read_json(exp/f'results/{raw_folder(g, config, provenance)}/{index}-{g}.json')
            if not raw or raw.get('execution') != 'batch':
                continue  # nothing measured: survive reports that
            wanted = {t['id'] for t in frozen[g]}
            rows = [t for t in raw.get('methods', []) if t['id'] in wanted]
            if {t['id'] for t in rows} == wanted and all(usable_lines(t) for t in rows if t['id'] in members[g]):
                absent.append(index)
                break
    return absent


def projections_current(exp, config):
    """Resume gate of a completed batch cover stage."""
    return not absent_projections(exp, config)


def aggregate(exp,config):
    groups=group_names(config)
    commits=read_csv(exp/'results/commits.csv')
    curves={int(r['index']):r for r in read_csv(exp/'results/survival.csv')}
    scope={r['file'] for r in read_json(exp/'population/scope.json')['classes']}
    indices=[int(r['index']) for r in read_csv(exp/'results/coverage-commits.csv')]
    aliases=read_json(exp/'results/coverage-index-aliases.json',{})
    # A production map can be large. Changed-line aggregation only needs the
    # current and predecessor maps, even across a skipped predecessor alias.
    @lru_cache(maxsize=2)
    def line_maps(i):
        result = {}; passing = {}
        failed_build = i != 0 and read_json(exp/f'results/builds/{i}.json', {}).get('build') == 'fail'
        for g in groups:
            path = exp/f'results/coverage/{i}-{g}-lines.csv'
            if failed_build or not result_exists(path):
                result[g] = passing[g] = None
                continue
            rows = read_csv(path)
            data = {(r['file'],int(r['line'])):r['covered']=='yes' for r in rows}
            if len(data) != len(rows): raise RuntimeError('Duplicate coverage lines')
            result[g] = data
            # Legacy execution has one coverage run per group and no per-method lines.
            # A map without lines names no columns; the execution mode then decides.
            measured = 'covered_passing' in rows[0] if rows else config['survival'].get('execution') == 'batch'
            passing[g] = {(r['file'],int(r['line'])) for r in rows if r['covered_passing']=='yes'} if measured else None
        return result, passing

    missing=[];identical=[];mismatches=[]
    production = config['coverage'].get('universe') == 'production'
    scope_only = config['survival'].get('execution') == 'batch' and not production
    rows=[];zero=unavailable=0
    def flatten(image):return {(file,int(line)) for file,lines in image.items() for line in lines}
    by_index = {int(r['index']):r for r in commits}
    for i in indices:
        current, passing = line_maps(i)
        missing.extend(dict(index=i,group=g) for g,m in current.items() if m is None)
        available = [m.keys() for m in current.values() if m is not None]
        if available and any(m!=available[0] for m in available):
            mismatches.append(i)
            continue
        elif len(available)==len(groups):identical.append(i)
        commit = by_index.get(i)
        if not commit or commit['changes-src-main'] != 'yes' or not config['coverage']['changed_line']: continue
        change = read_json(exp/f'results/changes/{i}.json')
        post=flatten(change['post_image']);pre=flatten(change['pre_image'])
        previous, _ = line_maps(aliases.get(str(i-1), i-1))
        universe = available[0] if available else None
        if production and universe is None and curves[i]['evaluated'] == 'yes':
            universe = coordinates(exp, i, groups)
        row={k:commit[k] for k in ['index','sha','date','subject']}
        for category,changed in [('all',post),('scope',{p for p in post if p[0] in scope}),('other',{p for p in post if p[0] not in scope})]:
            executable=changed & universe if universe is not None and (not scope_only or category == 'scope') else None
            n=len(executable) if executable is not None else ''
            row[category+'_executable']=n
            for g in groups:
                count=sum(current[g][p] for p in executable) if executable is not None and current[g] is not None else ''
                row[category+'_'+g+'_covered']=count
                row[category+'_'+g+'_percent']=round(100*count/n,3) if n not in ['',0] and count!='' else ''
                row[category+'_'+g+'_covered_passing']=len(executable & passing[g]) if count!='' and passing[g] is not None else ''
        for g in groups:
            row[g+'_broken']=int(curves[i][g+'_broken'])
            before=previous[g]
            row[g+'_pre_image_covered']=sum(before[p] for p in pre&before.keys()) if before is not None else ''
        partition = 'scope' if scope_only else 'all'
        if row[partition+'_executable']=='':unavailable+=1
        elif row[partition+'_executable']==0:zero+=1
        rows.append(row)
    write_json(exp/'results/coverage-universe-mismatches.json',mismatches)
    if mismatches:raise RuntimeError('Executable line universes differ across groups')
    write_csv(exp/'results/changed-lines.csv',rows,list(rows[0]) if rows else ['index'])
    result=dict(coverage_indices=len(indices),production_changes=len(rows),identical_executable_line_sets=identical,missing=missing,zero_executable_change_commits=zero,unavailable_commits=unavailable)
    write_json(exp/'results/coverage-consistency.json',result)
    if production:
        last = max((i for i,r in curves.items() if r['evaluated'] == 'yes'), default=0)
        coverage_total.baseline(exp, groups, [(i, curves[i]['sha']) for i in sorted({0, last})])
    else:
        for ext in ('csv', 'md'):
            (exp/f'results/coverage-total.{ext}').unlink(missing_ok=True)
    return result


def run(exp,config):
    from ..dev_results import imported_for, imported_record, require_record
    provenance, imported = imported_for(exp, config, 'cover')
    adapter=JavaMavenAdapter(exp,config)
    commits=read_csv(exp/'results/commits.csv')
    skipped=skipped_commits(exp,config,commits)
    indices,aliases=coverage_indices(commits,skipped,config['coverage'])
    if config['coverage'].get('universe') == 'production':
        measured = (int(r['index']) for r in read_csv(exp/'results/survival.csv') if r['evaluated'] == 'yes')
        indices.update((0, max(measured, default=0)))
    if config['coverage']['changed_line']:
        for row in commits:
            if row['changes-src-main']!='yes':continue
            i=int(row['index']);sha=row['sha'];parent=adapter.git('rev-parse',sha+'^1')
            module=config['project']['module'].removeprefix('./').rstrip('/')
            prefix=module+'/' if module not in ['', '.'] else ''
            diff=adapter.git('diff','--no-ext-diff','--find-renames','-U0',parent,sha,'--',prefix+'src/main/java')
            pre,post=changed_lines(diff,module)
            write_json(exp/f'results/changes/{i}.json',dict(index=i,sha=sha,parent=parent,pre_image=pre,post_image=post,diff=diff))
    write_json(exp/'results/coverage-index-aliases.json',aliases)
    write_csv(exp/'results/coverage-commits.csv',[dict(index=i) for i in sorted(indices)],['index'])
    frozen=execution_groups(config, frozen_population(exp, config))
    batch=config['survival'].get('execution') == 'batch'
    # A group is its methods passing at t. A legacy coverage run executes them
    # only; a batch projection keeps every frozen method of the measurement and
    # counts the lines of those (stages/batch.py project_coverage).
    followed=execution_groups(config, followed_population(exp, config))
    def job(i,g):
        # Every followed method runs: one failing at the index executes lines too.
        raw=adapter.coverage(i,[],followed[g],group=g)
        if raw['status']!='evaluated':raise RuntimeError('Coverage report failed')
        log(exp,f'cover: {i} {g} recorded',config)
    shas = {int(r['index']): r['sha'] for r in commits}
    shas[0] = read_json(exp/'results/anchor.json')['sha']
    buildable = [i for i in sorted(indices) if i == 0 or read_json(exp/f'results/builds/{i}.json')['build'] == 'ok']
    for i in buildable:
        for g in imported:
            raw = imported_record(exp, f'results/raw-coverage/{i}-{g}.json', sha=shas[i], method_ids=[m['id'] for m in (frozen if batch else followed)[g]], provenance=provenance)
            if raw.get('status') != 'evaluated':
                raise RuntimeError('Imported coverage report failed')
            require_record(exp, provenance, f'results/coverage/{i}-{g}-lines.csv')
    if batch:
        from .batch import project_coverage
        # Also an index the changed-line report does not consume: a later import of
        # these results needs the line map of every evaluated index.
        for i in sorted({*buildable, *absent_projections(exp, config)}):
            project_coverage(exp, config, i)
    pending = [(i, g) for i in buildable for g in frozen if g not in imported and not batch]
    for i in buildable:
        if all(g in imported for g in frozen):
            validate_index(exp, i, frozen)
            release_checkout(exp, config, i)
    with measurement_session(adapter, 'cover', bool(pending)):
        # Bound queued work so only active workers can materialize checkouts.
        from ..runner.dispatch import dispatch
        remaining = Counter(i for i, _ in pending)
        def completed(item, result):
            i, _ = item
            remaining[i] -= 1
            if remaining[i] == 0:
                validate_index(exp, i, frozen)
                release_checkout(exp, config, i)
        dispatch(pending, config['runner']['workers']['cover'], lambda item, active: (None, None),
                 lambda item, context: job(*item), completed)
    # Restrict the stored changed-line images to executable coordinates.
    for row in commits:
        i=int(row['index']);path=exp/f'results/changes/{i}.json'
        if not path.exists():continue
        change=read_json(path)
        for key,image_index in [('pre_image',i-1),('post_image',i)]:
            image_index=aliases.get(str(image_index),image_index)
            first_dev=group_names(config)[0]
            universe_path=exp/f'results/coverage/{image_index}-{first_dev}-lines.csv'
            if result_exists(universe_path):
                universe={(r['file'],int(r['line'])) for r in read_csv(universe_path)}
                change[key]={f:[n for n in ns if (f,n) in universe] for f,ns in change[key].items()}
        write_json(path,change)
    result=aggregate(exp,config)
    from ..report import per_test
    per_test.build(exp,config)
    return f'{result["coverage_indices"]} coverage indices; {result["production_changes"]} production changes'
