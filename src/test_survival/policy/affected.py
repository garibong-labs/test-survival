"""Ordered policy decisions over shared physical executions.

A logical row belongs to a policy/group/segment. Physical runs never contain
selection carries and can satisfy multiple logical consumers at the same SHA.
"""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

from ..io import read_json, write_json, write_csv
from ..selection import Selector, carry, executed, counts
from ..adapters.dependencies import RECORD_VERSION
from ..rules.coverage import coordinates, projected_lines, usable_lines
from ..rules.survival import retire_cumulative
from ..work import release_checkout
from .config import active_plan, regenerates, COVERAGE_VERSION, MARKERS
from .accounting import accounted, SelectionLedger
from .segments import execution_id, key, segment, regenerate, evaluate, state_changes, STATE_CHANGES
from .execute import Runs, baseline_tests, baseline_observations, generator_methods, screening_exclusions, settle


def logical_path(b, policy, group, number, index):
    return b.exp/f'results/policy/{policy}/decisions/{group}/{number}/{index}.json'


RECORD_WRITERS = 8


def write_records(records):
    """Publish independent (path, record) pairs; a failed write is raised.

    Every record is its own atomic, synced file, and one commit writes one per
    executed source file. The time is spent waiting for each sync, so the
    waits overlap; no record's content or name depends on the others.
    """
    with ThreadPoolExecutor(max_workers=RECORD_WRITERS) as writers:
        for _ in writers.map(lambda item: write_json(*item), records):
            pass


def current_dependencies(row):
    record = row.get('dependency_record') or {}
    return record.get('version') == RECORD_VERSION and record.get('selection') == 'affected'


def records_complete(b):
    """Read-only resume check for logical decisions and their actual origins."""
    # Bound retained coverage evidence during a long audit. The cache belongs
    # only to this invocation, so a later audit sees replacements and repairs.
    @lru_cache(maxsize=32)
    def evidence(path):
        raw = read_json(path, {})
        return raw, {key(r):r for r in raw.get('methods', [])}

    @lru_cache(maxsize=2)
    def universe(index):
        return coordinates(b.path, index, b.groups)

    for policy in b.options['set']:
        p = policy['name']
        segments = read_json(b.exp/f'results/policy/{p}/segments.json')
        if segments is None: return False
        for g, entries in segments.items():
            for number, s in enumerate(entries):
                if s['segment'] == 1: continue
                end = entries[number+1]['start'] if number+1 < len(entries) else max(b.by_index)
                # Index of each member's most recent execution, while that execution
                # passed. A carry must continue it (see Decisions.measure).
                latest = {}
                for index in range(s['start'], end+1):
                    if index != s['start'] and not b.evaluable(index): continue
                    raw, rows = evidence(logical_path(b,p,g,s['segment'],index))
                    if raw.get('sha') != b.by_index[index]['sha'] or set(rows) != {key(t) for t in s['tests']}: return False
                    for k,row in rows.items():
                        if not usable_lines(row) or not current_dependencies(row): return False
                        origin = row.get('last_executed_index')
                        if origin is None or not s['start'] <= origin <= index: return False
                        projection = None
                        if row.get('selection_action') == 'carried':
                            if raw.get('coverage_universe') == 'production':
                                projection = universe(index)
                            if origin >= index or row.get('carried_from_index') != origin or k not in latest or latest[k] != origin: return False
                            _, prior = evidence(logical_path(b,p,g,s['segment'],origin))
                            actual = prior.get(k, {})
                            if projected_lines(actual, projection) != row.get('lines'): return False
                            if actual.get('selection_action') != 'executed' or any(actual.get(n) != row.get(n) for n in
                                    ('state','dependency_record','last_executed_index','last_executed_sha')): return False
                        elif row.get('selection_action') != 'executed' or origin != index: return False
                        # A pass whose coverage retry did not pass is never carried
                        # (selection.reason: disagreeing repair).
                        elif row.get('state') == 'pass' and row.get('remeasured_state') in (None, 'pass'): latest[k] = index
                        else: latest.pop(k, None)
                        physical, physical_rows = evidence(b.exp/f'results/policy/runs/{execution_id(row)}/{origin}.json')
                        actual = physical_rows.get(k, {})
                        if (physical.get('sha') != b.by_index[origin]['sha'] or actual.get('selection_action') != 'executed'
                                or projected_lines(actual, projection) != row.get('lines')
                                or any(actual.get(n) != row.get(n) for n in ('dependency_record','last_executed_sha'))): return False
                        # The logical row of an earlier tool version can say that the retry
                        # passed while the physical origin recorded that it did not.
                        if row.get('state') == 'pass' and actual.get('remeasured_state') not in (None, 'pass'):
                            if row.get('selection_action') == 'carried': return False
                            latest.pop(k, None)
    return True


class Decisions:
    def __init__(self, b, runs):
        self.b, self.runs = b, runs
        self.selector = Selector(runs.adapter)
        self.production = runs.adapter.config.get('coverage', {}).get('universe') == 'production'
        self.history = {}
        self.phase = defaultdict(int)

    def physical(self, index, wanted, context):
        """Reuse same-index actual executions; repair only unusable observations."""
        observed = {}; missing = []; old = {}
        physical_records = {}; baseline_records = {}
        sha = self.b.by_index[index]['sha']
        for k,t in wanted.items():
            digest = execution_id(t)
            if digest not in physical_records:
                raw = read_json(self.runs.path(index, digest), {})
                physical_records[digest] = raw, {key(r):r for r in raw.get('methods', [])}
            raw, rows = physical_records[digest]
            row = rows.get(k)
            if row and raw.get('sha') == sha:
                old[k] = row
                if row.get('selection_action') == 'executed' and current_dependencies(row) and usable_lines(row):
                    observed[k] = row
                    continue
            # Matching baseline actual executions can initialize a boundary;
            # a baseline selection carry cannot initialize the new segment.
            for g in self.b.groups:
                if g not in baseline_records:
                    baseline = self.b.raw(index, g)
                    baseline_records[g] = baseline, {key(r):r for r in baseline.get('methods', []) if r.get('execution_hash')}
                baseline, baseline_rows = baseline_records[g]
                candidate = baseline_rows.get(k)
                if (candidate and baseline.get('sha') == sha and candidate.get('selection_action') == 'executed'
                        and current_dependencies(candidate) and usable_lines(candidate)):
                    observed[k] = {**t, **candidate, 'id':t['id']}
                    break
            if k not in observed: missing.append(t)
        if missing:
            self.runs.initialize()
            suffix = self.phase[index]; self.phase[index] += 1
            batch = self.runs.adapter.worker(dict(action='policy-survive', index=index, sha=sha, group='policy-survival',
                        methods=missing, scope_files=[c['file'] for c in self.b.scope['classes']],
                        scope_classes=[c['class'] for c in self.b.scope['classes']],
                        excluded_files=sorted(self.runs.excluded_for(missing)),
                        output=f'results/policy/batches/{index}-affected-{suffix}.json',
                        work=f'work/policy-survive/{index}-affected-{suffix}'))
            for row in batch['methods']:
                k = key(row)
                verdict = {n:old[k][n] for n in ('state','message','flaky') if n in old[k]} if k in old else None
                observed[k] = executed(settle({**wanted[k], **row}, verdict, []), index, sha, context)
        if set(observed) != set(wanted): raise ValueError('Incomplete affected policy physical batch')
        grouped = defaultdict(list)
        for k,t in wanted.items(): grouped[execution_id(t)].append(observed[k])
        records = []
        for digest, rows in grouped.items():
            prior, prior_rows = physical_records[digest]
            combined = dict(prior_rows) if prior.get('sha') == sha else {}
            combined.update({key(r):r for r in rows})
            record = dict(index=index, sha=sha, status='evaluated', coverage_version=COVERAGE_VERSION,
                          coverage_status='complete' if all(usable_lines(r) for r in combined.values()) else 'missing',
                          methods=list(combined.values()))
            records.append((self.runs.path(index, digest), record))
        write_records(records)
        self.runs.needed.update((digest,index) for digest in grouped)
        return observed

    def measure(self, index, consumers, *, boundary=False):
        """consumers: (policy, group, segment). Every segment member is judged."""
        if not consumers: return {}
        sha = self.b.by_index[index]['sha']
        self.runs.initialize()
        context = self.selector.context(index, sha)
        wanted = {}; decisions = {}; previous = {}
        universe = None
        for p,g,s in consumers:
            slot = (p,g,s['segment'])
            path = logical_path(self.b,p,g,s['segment'],index)
            saved = read_json(path, {})
            saved_rows = {key(r):r for r in saved.get('methods', [])} if saved.get('sha') == sha else {}
            rows = {}; previous[slot] = saved_rows
            for t in s['tests']:
                k = key(t)
                prior = self.history.get((*slot,k))
                if saved_rows.get(k, {}).get('selection_action') == 'executed':
                    # The member was executed at this index. That verdict outranks a
                    # carry from an earlier index: only its coverage is repaired.
                    wanted[k] = t
                elif not boundary and not self.selector.decision(prior,index,sha,context,start=s['start']):
                    rows[k] = carry(prior)
                    if self.production:
                        if universe is None:
                            universe = coordinates(self.b.path, index, self.b.groups)
                        rows[k]['lines'] = projected_lines(prior, universe)
                else:
                    wanted[k] = t
            decisions[slot] = rows
        physical = self.physical(index,wanted,context) if wanted else {}
        result = {}
        for p,g,s in consumers:
            slot = (p,g,s['segment']); rows = decisions[slot]
            for t in s['tests']:
                k = key(t)
                if k not in rows:
                    row = physical[k]
                    prior = previous[slot].get(k)
                    if prior and prior.get('selection_action') == 'carried':
                        prior = None  # A carry the selector no longer accepts is not a verdict of this index.
                    verdict = {n:prior[n] for n in ('state','message','flaky') if n in prior} if prior else None
                    evidence = ('state','message','flaky','lines','dependency_record',
                                'last_executed_index','last_executed_sha','remeasured_state')
                    # Replaying identical cached evidence is not remeasurement.
                    # In particular, a cached compile failure must not acquire
                    # an unusable-coverage marker merely because we resumed.
                    if prior and all(prior.get(n) == row.get(n) for n in evidence):
                        rows[k] = prior
                    else:
                        rows[k] = settle({**t, **row}, verdict, [])
                        # `physical` has already settled a retry against the
                        # physical verdict. Its `state` is that verdict, not what
                        # the retry observed: keep the observed outcome, so a
                        # disagreeing repair is never carried.
                        if verdict is not None and row.get('remeasured_state') is not None:
                            rows[k]['remeasured_state'] = row['remeasured_state']
                rows[k] = {**rows[k], 'id':key(t)}
                # The history is the member's most recent execution. A member that
                # did not pass has no carriable row: it is requested at every
                # evaluated commit, and an older pass is never carried over a failure.
                if rows[k]['state'] != 'pass':
                    self.history.pop((*slot,k), None)
                elif not self.production or rows[k].get('selection_action') != 'carried':
                    self.history[(*slot,k)] = rows[k]
            record = dict(index=index,sha=sha,segment=s['segment'],selection='affected',methods=list(rows.values()),
                          selection_counts=counts(rows.values()))
            if self.production:
                record['coverage_universe'] = 'production'
            write_json(logical_path(self.b,p,g,s['segment'],index),record,compress=True)
            result[p,g] = record['methods']
        return result


def survive(b, plan, pools, step):
    plan = active_plan(b,plan)
    pools = {k:v for k,v in pools.items() if any(p['group'] == k[0] and p['index'] == k[1] for p in plan['pools'])}
    frozen = baseline_tests(b); runs = Runs(b,step)
    runs.excluded = screening_exclusions(b.exp,pools,frozen,b.path,generator_methods(b))
    for tests in [*frozen.values(),*pools.values()]: runs.register(tests)
    decisions = Decisions(b,runs)
    policies = {p['name']:p for p in b.options['set']}
    current = {p:{g:segment(1,0,ts,[]) for g,ts in frozen.items()} for p in policies}
    segments = {p:{g:[s] for g,s in gs.items()} for p,gs in current.items()}
    passing = {p:{g:{key(t) for t in s['tests']} for g,s in gs.items()} for p,gs in current.items()}
    points = {p:{(x['group'],x['index']) for x in plan['points'] if x['trigger']==policy['trigger']
                 and x['index'] is not None and regenerates(b,x['group'],policy)} for p,policy in policies.items()}
    curves = defaultdict(list); changes = defaultdict(list)
    missing = defaultdict(dict); ledger = defaultdict(list); selection_at = {p:SelectionLedger() for p in policies}
    def emit(commit,p,event,stats):
        row = {k:commit[k] for k in ('index','sha','date','subject','evaluated')}; row['event'] = event
        for g in b.groups: row.update({g+'_'+k:v for k,v in stats[g].items()})
        curves[p].append(row)
    def record(p,g,index,rows,event):
        useful = [accounted(r) for r in rows if r['state'] not in MARKERS]
        ledger[p].append(dict(index=index,group=g,event=event,**counts(useful)))
        selection_at[p].record(index,g,useful)
        if any(not usable_lines(r) for r in useful): missing[p][index,g] = 'missing usable per-test coverage'
    for commit in b.curves:
        index = int(commit['index']); evaluable = index > 0 and b.evaluable(index)
        consumers = [(p,g,s) for p,gs in current.items() for g,s in gs.items() if s['segment'] > 1]
        measured = decisions.measure(index,consumers) if evaluable else {}
        regenerated = []; boundary_rows = []
        for p,policy in policies.items():
            stats = {}
            for g in b.groups:
                s = current[p][g]; observations = []
                if evaluable:
                    if s['segment'] == 1:
                        observations = baseline_observations(b,index,g,s['tests'])
                    else: observations = measured[p,g]
                    record(p,g,index,observations,'evaluate')
                passing[p][g],broken,recovered,stats[g] = evaluate(s,passing[p][g],observations,evaluated=evaluable)
                changes[p].extend(state_changes(index,commit['sha'],g,s['segment'],broken,recovered))
            emit(commit,p,'evaluate',stats)
            triggered = [g for g in b.groups if (g,index) in points[p]]
            for g in triggered:
                # Fill keeps the members passing at this commit and replaces the others.
                s = regenerate(current[p][g],passing[p][g],pools[g,index],action=policy['action'],developer=g in b.dev,seed=b.options['fill_seed'],index=index)
                current[p][g] = s; segments[p][g].append(s)
                regenerated.append((p,g,s))
            # The regeneration row follows the boundary measurement below.
            if triggered: boundary_rows.append((p,stats))
        boundary = decisions.measure(index,regenerated,boundary=True) if regenerated else {}
        for p,g,s in regenerated:
            record(p,g,index,boundary[p,g],'regenerate')
            # A new segment starts from its members' verdicts at the
            # regeneration commit, not from an assumed pass.
            passing[p][g] = {r['id'] for r in boundary[p,g] if r['state'] == 'pass'}
        entered = {(p,g) for p,g,_ in regenerated}
        for p,stats in boundary_rows:
            for g in b.groups:
                if (p,g) in entered:
                    _,_,_,stats[g] = evaluate(current[p][g],passing[p][g],[],evaluated=False)
                # A segment's first row reports no change; other groups do not
                # report their changes a second time.
                stats[g]['broken'] = stats[g]['recovered'] = 0
            emit(commit,p,'regenerate',stats)
        progress_counts = {a:sum(ledger.completed[a] for ledger in selection_at.values()) for a in ('executed','carried')}
        write_json(b.exp/'results/policy/selection-progress.json',
                   dict(config_hash=step.digest, index=index, **progress_counts))
        release_checkout(b.exp,b.execution_config,index)
    for p in policies:
        directory = b.exp/'results/policy'/p
        write_json(directory/'segments.json',segments[p])
        write_csv(directory/'survival.csv',curves[p],list(curves[p][0]))
        write_csv(directory/'state-changes.csv',changes[p],STATE_CHANGES)
        retire_cumulative(directory)
        write_csv(directory/'coverage-missing.csv',[dict(index=i,sha=b.by_index[i]['sha'],group=g,reason=r) for (i,g),r in sorted(missing[p].items())],['index','sha','group','reason'])
        write_json(directory/'selection-phases.json',ledger[p])
        totals = selection_at[p].rows()
        write_json(directory/'selection-counts.json',totals)
        write_json(directory/'final-summary.json',dict(selection='affected',selection_totals=selection_at[p].totals(b.groups),
                         **({'coverage_scope':'production'} if b.execution_config.get('coverage', {}).get('universe') == 'production' else {})))
    write_json(b.exp/'results/policy/needed-runs.json',[dict(execution_hash=h,index=i) for h,i in sorted(runs.needed)])
