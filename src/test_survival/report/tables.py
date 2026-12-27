from ..denominators import followed_population
from ..config import group_names,group_labels
from ..rules.survival import FAILURES
"""Report tables retain the reference's ordering, punctuation, and rounding.

Tests at t is the outcome of generation, over every frozen method. Every other
table is over a group's methods passing at t: the denominator of survival and
the methods whose lines are the group's coverage.
"""
from collections import Counter, defaultdict
from statistics import median
from ..io import result_exists, read_csv,read_json,atomic_text,write_json
from ..panel import notify


def md(value):return str(value).replace('|','\\|').replace('\n',' ')
def pct(n,d):return f'{n} ({100*n/d:.1f}%)' if d else f'{n} (n/a)'


def build(exp,config):
    groups=group_names(config)
    labels=group_labels(config)
    counts={g:len(rows) for g,rows in followed_population(exp, config).items()}
    tests_at_t(exp,groups,labels)
    curves=read_csv(exp/'results/survival.csv');changes=read_csv(exp/'results/state-changes.csv')
    last=curves[-1]
    events=[r for previous,r in zip([None,*curves],curves) if previous is None or r['index']==last['index']
            or any(r[g+'_alive']!=previous[g+'_alive'] for g in groups)]
    lines=['# Table 1. Survival by event','','Cells show methods passing at the index, of the group\'s methods passing at t. Rows are t (where every one of them passes), the last index and every index where a count changed.','','| Index | Date | Subject | '+' | '.join(labels[g] for g in groups)+' |','|---:|---|---|'+'---:|'*len(groups)]
    for r in events:lines.append('| '+' | '.join([r['index'],r['date'][:10],md(r['subject']),*[pct(int(r[g+'_alive']),counts[g]) for g in groups]])+' |')
    atomic_text(exp/'results/table1-survival-by-event.md','\n'.join(lines)+'\n')
    notify(exp)
    lines=['# Table 2. Breaking and recovering commits','','Broken: methods that passed at the previous evaluated commit and do not pass here, with their failure kinds. Recovered: methods that did not pass at the previous evaluated commit and pass here.','','| Index | '+' | '.join(labels[g]+' '+kind for g in groups for kind in ('broken','recovered'))+' |','|---:|'+'---|---:|'*len(groups)]
    # One pass: a method can break and recover many times over the range.
    broke=defaultdict(Counter);recovered=Counter()
    for r in changes:
        slot=(int(r['index']),r['group'])
        if r['change']=='broke':broke[slot][r['state']]+=1
        else:recovered[slot]+=1
    for index in sorted({i for i,_ in [*broke,*recovered]}):
        cells=[]
        for g in groups:
            kinds=broke[index,g]
            broken=sum(kinds.values())
            cells.append(str(broken)+(' ('+', '.join(f'{k}: {v}' for k,v in sorted(kinds.items()))+')' if broken else ''))
            cells.append(str(recovered[index,g]))
        lines.append('| '+str(index)+' | '+' | '.join(cells)+' |')
    atomic_text(exp/'results/table2-breaking-commits.md','\n'.join(lines)+'\n')
    notify(exp)
    scope_only = config['survival'].get('execution') == 'batch' and config.get('coverage', {}).get('universe') != 'production'
    rows=read_csv(exp/'results/changed-lines.csv')
    for row in rows:
        for key in row:
            if key.endswith(('_covered','_covered_passing','_executable','_broken')) and row[key]!='':row[key]=int(row[key])
    coverage=read_json(exp/'results/coverage-consistency.json')
    lines=['# Table 3. Changed-line coverage','','A group is its methods passing at t. Coverage is the union over every one of them executed at the index, passing or failing there. "Passing only" restricts the union to methods passing at the index. Changed-line coordinates are the post-image added/modified lines. Build failures and missing coverage remain unavailable.','']
    totals={};passing_totals={};broken_totals={}
    for category in ['all','scope','other']:
        lines += ['## '+category.capitalize()+' files','','| Index | Subject | Executable lines | '+' | '.join(labels[g]+' covered' for g in groups)+' | '+' | '.join(labels[g]+' passing only' for g in groups)+' | '+' | '.join(labels[g]+' broken' for g in groups)+' |','|---:|---|---:|'+'---:|'*(3*len(groups))]
        if scope_only and category != 'scope':
            lines.append('Unavailable: batch execution measures scope files only.')
            totals[category] = dict(executable=None, **{g:None for g in groups})
            passing_totals[category] = {g:None for g in groups}; broken_totals[category] = {g:None for g in groups}
            continue
        visible=[r for r in rows if r[category+'_executable'] not in ['',0]]
        for row in visible:
            n=row[category+'_executable'];cells=[row['index'],md(row['subject']),str(n)]
            cells += [pct(row[category+'_'+g+'_covered'],n) if row[category+'_'+g+'_covered']!='' else 'unavailable' for g in groups]
            cells += [pct(value,n) if value!='' else 'unavailable' for g in groups for value in [row.get(category+'_'+g+'_covered_passing','')]]
            cells += [str(row[g+'_broken']) for g in groups]
            lines.append('| '+' | '.join(cells)+' |')
        common=[r for r in visible if all(r[category+'_'+g+'_covered']!='' for g in groups)]
        n=sum(r[category+'_executable'] for r in common)
        covered={g:sum(r[category+'_'+g+'_covered'] for r in common) for g in groups}
        broken={g:sum(r[g+'_broken'] for r in common) for g in groups}
        # Legacy execution holds no per-method lines: its passing-only values are
        # unavailable, also when no commit is listed and there is nothing to sum.
        batch=config['survival'].get('execution')=='batch'
        passing={g:sum(r[category+'_'+g+'_covered_passing'] for r in common) if batch and all(r.get(category+'_'+g+'_covered_passing','')!='' for r in common) else None for g in groups}
        totals[category]=dict(executable=n,**covered)
        # Kept apart from the per-group counts above, whose keys are group names.
        passing_totals[category]=passing;broken_totals[category]=broken
        lines.append('| Total | Common measured commits | '+str(n)+' | '+' | '.join(pct(covered[g],n) for g in groups)+' | '+' | '.join(pct(passing[g],n) if passing[g] is not None else 'unavailable' for g in groups)+' | '+' | '.join(str(broken[g]) for g in groups)+' |')
        lines.append('')
    lines.append(f'Production-change commits: {len(rows)}. Commits with zero executable changed lines: {coverage["zero_executable_change_commits"]}. Commits without an executable-line measurement: {coverage["unavailable_commits"]}.')
    atomic_text(exp/'results/table3-changed-line-coverage.md','\n'.join(lines)+'\n')
    notify(exp)
    lines=['# Table 4. Exposure versus break','','Exposure is coverage at c−1 of at least one executable pre-image changed line by a method executed there. Break is at least one method newly broken at c. Pure insertions are unexposed.','','| Exposure / break | '+' | '.join(labels[g] for g in groups)+' |','|---|'+'---:|'*len(groups)]
    if scope_only:
        lines.insert(3, 'Batch exposure uses scope files only.')
    exposure={g:Counter() for g in groups}
    for row in rows:
        for g in groups:
            pre=row[g+'_pre_image_covered'];post=row[('scope_' if scope_only else 'all_')+g+'_covered']
            if pre=='' or post=='':exposure[g]['unavailable']+=1
            else:exposure[g][(pre>0,row[g+'_broken']>0)]+=1
    for label,key in [('Exposed / broken',(True,True)),('Exposed / none broken',(True,False)),('Unexposed / broken',(False,True)),('Unexposed / none broken',(False,False)),('Unavailable','unavailable')]:
        lines.append('| '+label+' | '+' | '.join(str(exposure[g][key]) for g in groups)+' |')
    atomic_text(exp/'results/table4-exposure-vs-break.md','\n'.join(lines)+'\n')
    notify(exp)
    lines=['# Coverage at t','','| Scope file | Executable lines | '+' | '.join(labels[g] for g in groups)+' |','|---|---:|'+'---:|'*len(groups)]
    scope={r['file'] for r in read_json(exp/'population/scope.json')['classes']}
    maps={}
    for g in groups:
        path=exp/f'results/coverage/0-{g}-lines.csv'
        maps[g]={(r['file'],int(r['line'])):r['covered']=='yes' for r in read_csv(path)} if result_exists(path) else None
    available=[m for m in maps.values() if m is not None];baseline={}
    for file in sorted(scope):
        keys={p for p in available[0] if p[0]==file} if available else set()
        covered={g:sum(maps[g][p] for p in keys) if maps[g] is not None else None for g in groups}
        baseline[file]=dict(executable=len(keys),**covered)
        lines.append('| '+file+' | '+str(len(keys))+' | '+' | '.join(pct(covered[g],len(keys)) if covered[g] is not None else 'unavailable' for g in groups)+' |')
    atomic_text(exp/'results/coverage-t.md','\n'.join(lines)+'\n')
    notify(exp)
    coverage.update(totals=totals,totals_passing_only=passing_totals,totals_broken_in_listed_commits=broken_totals,baseline=baseline);write_json(exp/'results/coverage-consistency.json',coverage)
    outcomes(exp,groups,labels,counts)
    per_test_table(exp,config,groups,labels)


def tests_at_t(exp,groups,labels):
    """The outcome of generation: every frozen method, by its state at t."""
    rows=read_csv(exp/'results/tests-at-t.csv')
    kinds=sorted(FAILURES)
    lines=['# Tests at t','','Every frozen method is run at t, where generation ends. Methods passing at t are the group from t on: the denominator of survival and the methods whose lines are the group\'s coverage. A method that does not pass at t is counted here only.','',
           '| Group | Methods | Passing at t | Not passing at t | '+' | '.join(kinds)+' |','|---|---:|---:|---:|'+'---:|'*len(kinds)]
    for g in groups:
        states=Counter(r['state'] for r in rows if r['group']==g);total=sum(states.values())
        lines.append('| '+' | '.join([labels[g],str(total),pct(states['pass'],total),pct(total-states['pass'],total),*[str(states[k]) for k in kinds]])+' |')
    atomic_text(exp/'results/tests-at-t.md','\n'.join(lines)+'\n')
    notify(exp)


def outcomes(exp,groups,labels,counts):
    rows=read_csv(exp/'results/test-outcomes.csv')
    lines=['# Table 5. Test outcomes','','Methods are the group\'s methods passing at t. Always pass: passes at every evaluated commit. Recovered: did not pass at one or more evaluated commits and passes at the last one. Broken at end: does not pass at the last evaluated commit, split by its state there. Broken commits: evaluated commits where a method did not pass, over methods with at least one.','',
           '| Group | Methods | Always pass | Recovered | Broken at end | Compile failure | Run failure | Absent | Broken commits: median | min | max |','|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for g in groups:
        members=[r for r in rows if r['group']==g];kinds=Counter(r['outcome'] for r in members)
        ended=Counter('compile' if r['last_state']=='compile-fail' else 'absent' if r['last_state']=='absent' else 'run' for r in members if r['outcome']=='broken-at-end')
        spans=[int(r['broken_commits']) for r in members if int(r['broken_commits'])]
        lines.append('| '+' | '.join([labels[g],str(counts[g]),*[pct(kinds[k],counts[g]) for k in ('always-pass','recovered','broken-at-end')],
                                      *[str(ended[k]) for k in ('compile','run','absent')],
                                      *([f'{median(spans):g}',str(min(spans)),str(max(spans))] if spans else ['n/a']*3)])+' |')
    atomic_text(exp/'results/table5-test-outcomes.md','\n'.join(lines)+'\n')
    notify(exp)


def per_test_table(exp,config,groups,labels):
    from . import per_test
    path=exp/'results/table6-per-test-changed-line-coverage.md'
    values=per_test.summary(exp,config)
    if values is None:
        path.unlink(missing_ok=True)
        return
    share=lambda value:f'{100*value:.2f}%' if value is not None else 'n/a'
    lines=['# Table 6. Per-test changed-line coverage','','Methods are the group\'s methods passing at t. A pair is one test method at one evaluated commit with at least one executable changed line, where the method ran (passing or failing). A pair touches when the method executes at least one of that commit\'s changed lines.','',
           '| Group | Union covered / executable | Pairs | Pairs touching | Mean coverage, all pairs | Mean coverage, touching pairs | Best single test, mean over commits | Methods with pairs, none touching | Methods without a pair |','|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for g in groups:
        v=values[g]
        lines.append('| '+' | '.join([labels[g],f'{v["union_covered"]} / {v["executable"]} ({share(v["union_covered"]/v["executable"] if v["executable"] else None)})',str(v['pairs']),
                                      pct(v['touching_pairs'],v['pairs']),share(v['mean_fraction']),share(v['mean_fraction_touching']),share(v['mean_best_single']),
                                      f'{v["never_touching"]} / {v["methods"]}',f'{v["no_pairs"]} / {v["methods"]}'])+' |')
    lines += ['','The union is line-weighted over all commits. The per-test means are pair-weighted. A method without a pair was not observed at any commit with executable changed lines (its group\'s coverage was unavailable there, or the method did not run): whether it touches changed lines is unknown.']
    atomic_text(path,'\n'.join(lines)+'\n')
    notify(exp)
