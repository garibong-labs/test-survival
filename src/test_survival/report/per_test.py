"""Changed-line coverage of individual test methods, from recorded lines only.

No Java is launched. A group is its methods passing at t. A (method, index)
pair exists for every one of them that ran at an evaluated index with at
least one executable changed line: passing or failing, executed there or
carried by affected selection. Compile failures and absent methods did not
run and form no pair, and a method that does not pass at t forms none.

A JavaScript group's changed-line coverage also holds the lines that ran
outside every test (rules/coverage.py outside_lines). They are no method's
lines, so they are in no pair and not in `union_covered`; the union is checked
against the group's coverage with them added.

A method whose record holds no lines at all (a JavaScript test of a file that
timed out or crashed: the process ended before its lines were written) forms
no pair either. Its lines are unknown, not empty, so a break there is counted
as unmeasured. A record with an empty list of lines is a measured zero.
"""
from collections import defaultdict
from contextlib import contextmanager
import csv
import gzip
import io
import os
from pathlib import Path
from statistics import median
import tempfile

from ..config import group_names
from ..denominators import followed_population
from ..io import read_csv, read_json, resolve_path, write_csv
from ..rules.coverage import coordinates, outside_lines
from ..rules.survival import NOT_RUN

PAIRS=['index','sha','group','id','state','executable','covered']
COMMITS=['index','sha','group','executable','union_covered','executed','touching','max_covered','median_covered_touching','sum_covered']
TESTS=['group','id','commits_executed','commits_touching','mean_fraction','outcome','broke_touching','broke_not_touching','broke_unmeasured']
FILES=('per-test-changed-lines.csv','per-test-changed-lines-commits.csv','per-test-changed-lines-tests.csv')


def partition(config):
    return 'all' if config['coverage'].get('universe') == 'production' else 'scope'


@contextmanager
def pair_stream(path):
    """Write pairs as they are counted; publish the file when the caller finishes.

    The grid of methods and changed commits can hold millions of rows, so it is
    never kept in memory. An error leaves the published file as it was.
    """
    path=Path(path);target=path.with_name(path.name+'.gz')
    target.parent.mkdir(parents=True,exist_ok=True)
    fd,temporary=tempfile.mkstemp(dir=target.parent,prefix=target.name+'.',suffix='.tmp')
    try:
        with os.fdopen(fd,'wb') as raw:
            # No name and no time in the header: equal pairs give equal bytes.
            with gzip.GzipFile(filename='',mode='wb',fileobj=raw,compresslevel=6,mtime=0) as packed:
                with io.TextIOWrapper(packed,encoding='utf-8',newline='') as text:
                    writer=csv.DictWriter(text,fieldnames=PAIRS,lineterminator='\n')
                    writer.writeheader()
                    yield writer
            raw.flush();os.fsync(raw.fileno())
        os.replace(temporary,target)
        path.unlink(missing_ok=True)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def build(exp, config):
    """Return the number of pairs, or None when the records hold no per-method lines."""
    from ..dev_results import load_provenance
    from ..stages.survive import raw_folder
    results=exp/'results'
    if config['survival'].get('execution') != 'batch' or not config['coverage']['changed_line']:
        # Legacy execution measures one coverage run per group, and without
        # changed lines there is nothing to relate a method's lines to.
        for name in FILES:
            resolve_path(results/name).unlink(missing_ok=True)
        return None
    groups=group_names(config);part=partition(config)
    provenance=load_provenance(exp);followed=followed_population(exp, config)
    scope={r['file'] for r in read_json(exp/'population/scope.json')['classes']}
    commits=[];pairs=0
    totals={g:{t['id']:[0,0,0.0] for t in followed[g]} for g in groups}
    # Only a pair where the method broke is looked up again after the scan.
    breaks=[(c['group'],c['id'],int(c['index']),c['state']) for c in read_csv(results/'state-changes.csv') if c['change'] == 'broke']
    wanted={b[:3] for b in breaks}
    touched=set();unmeasured=set();unknown=set()
    with pair_stream(results/FILES[0]) as writer:
        for row in read_csv(results/'changed-lines.csv'):
            index=int(row['index'])
            # No coverage is not a measured zero: a method that ran there may have
            # executed a changed line.
            unmeasured.update((g,index) for g in groups if row[part+'_executable'] == ''
                              or (row[part+'_executable'] != '0' and row[f'{part}_{g}_covered'] == ''))
            if row[part+'_executable'] in ('','0'):
                continue
            universe=coordinates(exp, index, groups)
            executable=defaultdict(set);count=0
            for file,lines in read_json(results/f'changes/{index}.json')['post_image'].items():
                if part == 'scope' and file not in scope:
                    continue
                for line in lines:
                    if (file,int(line)) in universe:
                        executable[file].add(int(line));count+=1
            if count != int(row[part+'_executable']):
                raise RuntimeError(f'Executable changed lines differ from changed-lines.csv at index {index}')
            for g in groups:
                if row[f'{part}_{g}_covered'] == '':
                    continue  # coverage missing at this index: no partial per-test values
                raw=read_json(results/f'{raw_folder(g,config,provenance)}/{index}-{g}.json')
                union=set();covered=[]
                for t in raw['methods']:
                    if t['id'] not in totals[g] or t['state'] in NOT_RUN:
                        continue
                    if 'lines' not in t:
                        unknown.add((g,t['id'],index))
                        continue
                    hits={(f,n) for f,n in t['lines'] if n in executable.get(f,())}
                    union|=hits;covered.append(len(hits))
                    writer.writerow(dict(index=index,sha=row['sha'],group=g,id=t['id'],state=t['state'],executable=count,covered=len(hits)))
                    pairs+=1
                    total=totals[g][t['id']];total[0]+=1;total[2]+=len(hits)/count
                    if hits:
                        total[1]+=1
                        if (g,t['id'],index) in wanted:
                            touched.add((g,t['id'],index))
                beside={(f,n) for f,n in outside_lines(raw,followed[g])[0] if n in executable.get(f,())}
                if len(union|beside) != int(row[f'{part}_{g}_covered']):
                    raise RuntimeError(f'Per-test union differs from changed-lines.csv at index {index} for {g}')
                touching=[n for n in covered if n]
                commits.append(dict(index=index,sha=row['sha'],group=g,executable=count,union_covered=len(union),executed=len(covered),
                                    touching=len(touching),max_covered=max(covered,default=0),
                                    median_covered_touching=f'{median(touching):g}' if touching else '',sum_covered=sum(covered)))
        broke=defaultdict(lambda:[0,0,0])
        for group,name,index,state in breaks:
            # A method that did not compile or is absent executed no line at all.
            known=state in NOT_RUN or ((group,index) not in unmeasured and (group,name,index) not in unknown)
            broke[group,name][0 if (group,name,index) in touched else 1 if known else 2]+=1
        outcomes={(r['group'],r['id']):r['outcome'] for r in read_csv(results/'test-outcomes.csv')}
        tests=[dict(group=g,id=name,commits_executed=executed,commits_touching=touching,
                    mean_fraction=round(fraction/executed,6) if executed else '',outcome=outcomes[g,name],
                    broke_touching=broke[g,name][0],broke_not_touching=broke[g,name][1],broke_unmeasured=broke[g,name][2])
               for g in groups for name,(executed,touching,fraction) in totals[g].items()]
    write_csv(results/FILES[1],commits,COMMITS)
    write_csv(results/FILES[2],tests,TESTS)
    return pairs


def summary(exp, config):
    """Per-group Table 6 values, read from the two summary files."""
    results=exp/'results'
    if not (results/FILES[1]).exists():
        return None
    commits=read_csv(results/FILES[1]);tests=read_csv(results/FILES[2])
    result={}
    for g in group_names(config):
        rows=[r for r in commits if r['group']==g];members=[t for t in tests if t['group']==g]
        fractions=sum(int(r['sum_covered'])/int(r['executable']) for r in rows)
        pairs=sum(int(r['executed']) for r in rows);touching=sum(int(r['touching']) for r in rows)
        result[g]=dict(executable=sum(int(r['executable']) for r in rows),union_covered=sum(int(r['union_covered']) for r in rows),
                       indices=len(rows),pairs=pairs,touching_pairs=touching,
                       mean_fraction=fractions/pairs if pairs else None,
                       mean_fraction_touching=fractions/touching if touching else None,
                       mean_best_single=sum(int(r['max_covered'])/int(r['executable']) for r in rows)/len(rows) if rows else None,
                       # A method without a pair was never observed: it is not known to touch nothing.
                       never_touching=sum(t['commits_touching']=='0' and t['commits_executed']!='0' for t in members),
                       no_pairs=sum(t['commits_executed']=='0' for t in members),methods=len(members))
    return result
