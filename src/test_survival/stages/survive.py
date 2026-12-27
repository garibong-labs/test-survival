from ..denominators import frozen_population, population_digest, PASSING_AT_T
from ..work import release_checkout
from ..adapters.java_maven import JavaMavenAdapter
from ..adapters.run_reuse import cached_survival_record
from ..config import group_names, derived_source
from ..io import read_json,read_csv,write_json,write_csv,result_exists,resolve_path
from ..pipeline import log
from ..runner import measurement_session
from ..runner.dispatch import dispatch
from ..rules.survival import FAILURES, transition, outcome, retire_cumulative
from .. import formats
from ..rules.commits import skip_reason, coverage_indices
from ..rules.dev_denominator import derive_record,validate_derived_subsets


def skipped_commits(exp,config,commits):
    paths=read_json(exp/'results/commit-paths.json')
    if config['project']['language']=='javascript':
        from ..js.common import skip_reason as javascript_reason
        return {int(row['index']):reason for row in commits if (reason:=javascript_reason(config,paths[str(row['index'])]))}
    return {int(row['index']):reason for row in commits if (reason:=skip_reason(paths[str(row['index'])],config['project']['module'],config['range']['skip_untouched']))}


def raw_folder(group,config,provenance=None):
    imported = (provenance or {}).get('groups', {}).get(group)
    if imported:
        if imported.get('raw_folder'):
            return imported['raw_folder']
        folders = {p.split('/')[1] for p in imported['files'] if p.startswith(('results/raw/', 'results/raw-derived/'))}
        if len(folders) == 1:
            return folders.pop()
        if len(folders) > 1:
            raise RuntimeError('Ambiguous imported survival paths for '+group+'; reimport developer results')
    return 'raw-derived' if derived_source(config, group) else 'raw'


def aggregate(exp,config):
    """Survival of each group's methods passing at t, from the saved records.

    Index 0 is the anchor t, where generation ends: every frozen method is run
    there, and its state is the outcome of generation (tests-at-t.csv). The
    methods that pass there are the group from t on (passing-at-t.json). Only
    they are counted at the later commits, where every one of them is judged
    again; a method that does not pass at t is in no count, also when it
    passes later.
    """
    from ..dev_results import load_provenance
    provenance = load_provenance(exp)
    commits=read_csv(exp/'results/commits.csv');anchor=read_json(exp/'results/anchor.json')
    groups=group_names(config);skipped=skipped_commits(exp,config,commits)
    frozen=frozen_population(exp, config)
    at_t={};followed={};passing={};never={};history={}
    zero=dict(index='0',sha=anchor['sha'],date=anchor['date'],subject='t = '+config['anchor'])
    curves=[];changes=[];missing=[];failed=[]
    for commit in [zero,*commits]:
        i=int(commit['index'])
        build_ok=i==0 or i in skipped or read_json(exp/f'results/builds/{i}.json')['build']=='ok'
        ok=build_ok and i not in skipped
        if not build_ok:failed.append(i)
        row={k:commit[k] for k in ['index','sha','date','subject']};row['evaluated']='yes' if ok else 'no'
        for g in groups:
            broken=[];recovered=[]
            if build_ok:
                raw=read_json(exp/f'results/{raw_folder(g,config,provenance)}/{i}-{g}.json')
                if raw is None:
                    missing.append(dict(index=i,group=g));continue
                if i in skipped:
                    if raw.get('status')!='skipped-untouched':raise RuntimeError('Skipped commit has a measured record')
                else:
                    if {r['id'] for r in raw['methods']}!={r['id'] for r in frozen[g]}:
                        raise RuntimeError('Raw methods differ from the frozen denominator')
                    if i==0:
                        at_t[g]={m['id']:m['state'] for m in raw['methods']}
                        followed[g]=[r['id'] for r in frozen[g] if at_t[g][r['id']]=='pass']
                        passing[g]=set(followed[g]);never[g]=set(followed[g])
                        history[g]={name:dict(broken_commits=0,first_broken_index='',last_state='pass') for name in followed[g]}
                    if g not in history:continue  # no record at t: reported as missing below
                    for m in raw['methods']:
                        if m['state']!='pass' and m['state'] not in FAILURES:raise ValueError('Unknown method state: '+m['state'])
                    methods=[m for m in raw['methods'] if m['id'] in history[g]]
                    passing[g],broken,recovered=transition(passing[g],methods)
                    never[g]&=passing[g]
                    for m in methods:
                        seen=history[g][m['id']];seen['last_state']=m['state']
                        if m['state']!='pass':
                            seen['broken_commits']+=1
                            if seen['first_broken_index']=='':seen['first_broken_index']=i
                    changes.extend(dict(index=i,sha=commit['sha'],group=g,id=m['id'],change=change,state=m['state'],flaky=m.get('flaky',False))
                                   for change,rows in (('broke',broken),('recovered',recovered)) for m in rows)
            if g not in passing:continue
            row[g+'_alive']=len(passing[g]);row[g+'_broken']=len(broken);row[g+'_recovered']=len(recovered);row[g+'_never_failed']=len(never[g])
        curves.append(row)
    if missing:
        write_json(exp/'results/missing-survival-records.json',missing)
        raise RuntimeError('Missing survival records; resume survive stage')
    write_csv(exp/'results/tests-at-t.csv',[dict(group=g,id=r['id'],state=at_t[g][r['id']]) for g in groups for r in frozen[g]],formats.TESTS_AT_T)
    write_json(exp/PASSING_AT_T,followed)
    write_csv(exp/'results/survival.csv',curves,formats.survival(groups))
    write_csv(exp/'results/state-changes.csv',changes,formats.STATE_CHANGES)
    write_csv(exp/'results/test-outcomes.csv',[dict(group=g,id=name,outcome=outcome(seen['broken_commits'],seen['last_state']),**seen)
                                               for g in groups for name,seen in history[g].items()],formats.TEST_OUTCOMES)
    counts={folder:sum(result_exists(exp/f'results/{folder}/{r["index"]}-{g}.json') for g in groups if raw_folder(g,config,provenance)==folder for r in [zero,*commits] if int(r['index']) not in failed) for folder in ['raw','raw-derived']}
    n=len(commits)+1-len(failed)
    expected=sum(raw_folder(g,config,provenance)=='raw' for g in groups)*n
    derived_expected=sum(raw_folder(g,config,provenance)=='raw-derived' for g in groups)*n
    steps=list(zip(curves,curves[1:]))
    consistency=dict(transition_identity=all(b[g+'_alive']==a[g+'_alive']-b[g+'_broken']+b[g+'_recovered'] for a,b in steps for g in groups),
                     alive_within_denominator=all(0<=r[g+'_alive']<=len(followed[g]) for r in curves for g in groups),
                     never_failed_at_most_alive=all(r[g+'_never_failed']<=r[g+'_alive'] for r in curves for g in groups),
                     never_failed_nonincreasing=all(a[g+'_never_failed']>=b[g+'_never_failed'] for a,b in steps for g in groups),
                     index_zero_from_anchor=all(curves[0][g+'_alive']==len(followed[g]) and curves[0][g+'_broken']==0 and curves[0][g+'_recovered']==0 for g in groups),
                     frozen={g:len(frozen[g]) for g in groups},passing_at_t={g:len(followed[g]) for g in groups},frozen_sha256=population_digest(frozen),
                     raw_records=counts['raw'],expected_raw_records=expected,raw_count_matches=counts['raw']==expected and counts['raw-derived']==derived_expected,missing_records=[],build_fail_indices=failed,
                     measured_raw_records=counts['raw'],derived_raw_records=counts['raw-derived'],expected_measured_raw_records=expected,expected_derived_raw_records=derived_expected,skipped_indices=sorted(skipped))
    write_json(exp/'results/survival-consistency.json',consistency)
    retire_cumulative(exp/'results')
    return curves


def run(exp,config):
    if config['survival'].get('execution') == 'batch':
        from .batch import survive
        return survive(exp, config)
    from ..dev_results import imported_for, imported_record
    provenance, imported = imported_for(exp, config, 'survive')
    adapter=JavaMavenAdapter(exp,config)
    frozen=frozen_population(exp, config);groups=group_names(config)
    validate_derived_subsets(config['dev']['groups'], frozen)
    commits=read_csv(exp/'results/commits.csv');skipped=skipped_commits(exp,config,commits)
    write_csv(exp/'results/skipped-commits.csv',[dict(index=r['index'],sha=r['sha'],reason=skipped[int(r['index'])]) for r in commits if int(r['index']) in skipped],['index','sha','reason'])
    for row in commits:
        if int(row['index']) not in skipped:continue
        for group in groups:
            if group in imported:
                imported_record(exp, f'results/{raw_folder(group,config,provenance)}/{row["index"]}-{group}.json', sha=row['sha'], provenance=provenance)
                continue
            write_json(exp/f'results/{raw_folder(group,config,provenance)}/{row["index"]}-{group}.json',dict(index=int(row['index']),sha=row['sha'],group=group,phase='A',status='skipped-untouched'),compress=True)
    # The anchor t is the first measured index (see aggregate).
    anchor=read_json(exp/'results/anchor.json')
    evaluated=[dict(index='0',sha=anchor['sha']),*(r for r in commits if int(r['index']) not in skipped and read_json(exp/f'results/builds/{r["index"]}.json')['build']=='ok')]
    for row in evaluated:
        for g in imported:
            imported_record(exp, f'results/{raw_folder(g,config,provenance)}/{row["index"]}-{g}.json', sha=row['sha'], method_ids=[m['id'] for m in frozen[g]], provenance=provenance)
    measured=[g for g in groups if raw_folder(g,config,provenance)=='raw' and g not in imported]
    def prepare(item,pending):
        row,g=item
        cached=cached_survival_record(adapter,exp,int(row['index']),g,frozen[g])
        # A record written under the cumulative rule omits methods that had failed earlier.
        if cached is not None and any(t['state']=='dead' for t in cached['methods']):
            cached=None
        return None,cached
    def job(item,context):
        row,g=item
        return adapter.run_group(int(row['index']),g,frozen[g],exact=True)
    def completed(item,record):
        row,g=item; i=int(row['index'])
        if any(run.get('exit_code') in [-9,137] for f in record['files'] for run in [f['compile'],*f['runs']]):
            source=exp/f'results/raw/{i}-{g}.json';dest=exp/f'results/quarantine/{i}-{g}.json';dest.parent.mkdir(parents=True,exist_ok=True);physical=resolve_path(source);physical.replace(dest.with_name(dest.name+'.gz') if physical.suffix=='.gz' else dest)
            raise RuntimeError('Worker killed; quarantined raw record')
        if {m['id'] for m in record['methods']} != {m['id'] for m in frozen[g]}:
            raise RuntimeError('Raw methods differ from the frozen denominator')
        log(exp,f'survive: {i} {g} recorded',config)
    with measurement_session(adapter, 'survive', bool(measured and evaluated)):
        dispatch([(row,g) for row in evaluated for g in measured],config['runner']['workers']['survive'],prepare,job,completed)
    pending={g['name']:g['derive_from'] for g in config['dev']['groups'] if g['name'] in groups and derived_source(config, g['name']) and g['name'] not in imported}
    while pending:
        ready=[g for g,source in pending.items() if source not in pending]
        if not ready:raise RuntimeError('Derived group cycle')
        for g in ready:
            source=pending.pop(g)
            for row in evaluated:
                raw=read_json(exp/f'results/{raw_folder(source,config,provenance)}/{row["index"]}-{source}.json')
                write_json(exp/f'results/raw-derived/{row["index"]}-{g}.json',derive_record(raw,g,frozen[g]),compress=True)
    curves=aggregate(exp,config)
    # Prepare's builds remain live through their final workspace consumer.
    # Validate measured, imported and derived records before releasing anything.
    coverage, _ = coverage_indices(commits, skipped, config['coverage'])
    for row in evaluated:
        if int(row['index']) and int(row['index']) not in coverage:
            release_checkout(exp, config, row['index'])
    return 'Passing at the last index: '+', '.join(f'{g}={curves[-1][g+"_alive"]}' for g in groups)
