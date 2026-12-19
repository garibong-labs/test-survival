"""Commit execution deduplicated across policies by source hash and index."""
from collections import defaultdict
from pathlib import Path
import threading

from ..adapters.java_maven import JavaMavenAdapter
from ..io import read_json, write_json, write_csv
from ..rules.coverage import usable_lines
from ..rules.survival import retire_cumulative
from ..runner.dispatch import dispatch
from ..work import release_checkout
from ..selection import executed, FIELDS
from .artifacts import snapshot
from .accounting import accounted, SelectionLedger
from .config import COVERAGE_VERSION, MARKERS, active_plan, regenerates, reusable_run, unmet_rows
from .segments import execution_id, key, identity, segment, regenerate, assemble, evaluate, state_changes, STATE_CHANGES


class Runs:
    """Per-index execution of every method the policies need, deduplicated by
    source digest. Records are written by the measuring sites (prefetch windows
    and regeneration batches); `get` only reads them."""

    def __init__(self, baseline, step):
        self.b = baseline
        self.step = step
        self.adapter = JavaMavenAdapter(baseline.exp, baseline.execution_config)
        self.ready = False
        self.lock = threading.Lock()
        self.needed = set()
        self.catalog = defaultdict(dict)
        self.excluded = set()
        self.missing = {}
        self.held_indices = set()

    def initialize(self):
        with self.lock:
            if self.ready:
                return
            write_json(self.b.exp/'results/anchor.json', self.b.anchor)
            if self.adapter.build(0, self.b.anchor['sha'])['build'] != 'ok':
                raise RuntimeError('Policy anchor build failed')
            self.adapter.setup_runner()
            self.ready = True

    def register(self, tests):
        for t in tests:
            self.catalog[execution_id(t)][identity(t)] = t

    def path(self, index, digest):
        return self.b.exp/f'results/policy/runs/{digest}/{index}.json'

    def required(self, digest, members):
        """Members needed at an index: every member of the executing policies'
        active segments (`members`; None means the whole catalog entry).

        Legacy baseline records and pool screening carry pass/fail only. A
        policy table needs each member's lines at every commit; matching
        batch-baseline observations can supply those without execution.
        """
        return {ident for ident, t in self.catalog[digest].items() if members is None or key(t) in members}

    def seed_baseline(self, index, digest):
        """Import matching batch verdicts; unusable lines still require repair."""
        path = self.path(index, digest)
        if read_json(path) is not None:
            return
        observations = {}
        for group in self.b.groups:
            raw = self.b.raw(index, group)
            if raw.get('execution') != 'batch' or raw.get('coverage_version') != COVERAGE_VERSION:
                continue
            if raw.get('sha') != self.b.by_index[index]['sha']:
                raise ValueError('Batch baseline SHA differs at '+str(index))
            for t in raw.get('methods', []):
                if t.get('execution_hash') == digest and t.get('state') not in MARKERS and t.get('selection_action') != 'carried':
                    observations[identity(t)] = t
        if not observations:
            return
        methods = []
        for ident, t in self.catalog[digest].items():
            observed = observations.get(ident)
            methods.append({**t, **{k:observed[k] for k in ('state','message','flaky','lines','remeasured_state',*FIELDS) if k in observed}}
                           if observed else dict(t,state='not-selected',flaky=False,lines=[]))
        complete = all(usable_lines(t) for t in methods)
        self.step(f'run-{digest}-{index}', lambda:write_json(path, dict(index=index, sha=self.b.by_index[index]['sha'],
                  status='evaluated', coverage_version=COVERAGE_VERSION, coverage_status='complete' if complete else 'missing',
                  coverage_reason='' if complete else 'batch baseline lacks usable per-test coverage',
                  measurement_source='batch baseline', methods=methods)), outputs=[path])

    def run_index(self, index, digests, *, members=None, label=None, evaluated=None):
        """Measure the required members of `digests` at `index` that have no usable
        row yet, in one worker batch; the other rows of each record are kept
        when the record itself is current.

        A usable row is a real observation (not a not-selected marker)
        with its executed lines. `evaluated` names the members whose prior rows
        the policies evaluated from (None: every required member, the window's
        case): their lineless rows keep their verdict when measured again, and
        at the regeneration batch they are not measured at all, since that batch
        only adds the new composition. `label` names that second batch so its
        evidence does not overwrite the window's."""
        digests = sorted(digests)
        required = {h: self.required(h, members) for h in digests}
        consumed = {h: (required[h] if evaluated is None else {i for i, t in self.catalog[h].items() if key(t) in evaluated}) for h in digests}
        kept = {h: {} for h in digests}
        verdicts = {h: {} for h in digests}
        reasons = {}
        collected = []
        for h in digests:
            self.seed_baseline(index, h)
            prior = read_json(self.path(index,h), {})
            state = read_json(self.b.exp/f'state/policy-run-{h}-{index}.json', {})
            if state.get('status') == 'completed' and reusable_run(prior, required_methods=required[h]):
                continue
            current = state.get('status') == 'completed' and reusable_run(prior)  # an old-format record is replaced whole
            rows = {identity(t): t for t in prior.get('methods', []) if 'class' in t and 'method' in t} if current else {}
            for ident, t in self.catalog[h].items():
                row = rows.get(ident)
                usable = row is not None and row.get('state') not in MARKERS and usable_lines(row)
                if ident not in required[h]:
                    # Not needed here: keep a usable row another batch measured
                    # (the regeneration batch's new entrants), else write a marker.
                    if usable:
                        kept[h][ident] = row
                    else:
                        # A fill policy can select only part of a pool/file.
                        # Keep its full inventory without executing unused tests.
                        kept[h][ident] = dict(t, state='not-selected', message='not executed; outside active segments', flaky=False, lines=[])
                elif usable or (evaluated is not None and ident in consumed[h] and row is not None and row.get('state') not in MARKERS):
                    kept[h][ident] = row
                else:
                    if row is not None and row.get('state') not in MARKERS:
                        # This includes seeded baseline verdicts at regeneration,
                        # before a later segment consumes them. Coverage repair
                        # refreshes their lines, never their recorded verdict.
                        verdicts[h][ident] = {k: row[k] for k in ('state', 'message', 'flaky') if k in row}
                    collected.append(t)
            if any(not usable_lines(row) for row in kept[h].values()):
                reasons[h] = prior.get('coverage_reason', '')
        batch = None
        def measure():
            nonlocal batch
            if batch is not None:
                return batch
            self.initialize()
            sha = self.b.by_index[index]['sha']
            if self.adapter.build(index, sha)['build'] != 'ok':
                raise RuntimeError('Build differs from baseline at evaluable index '+str(index))
            suffix = f'-{label}' if label else ''
            batch = self.adapter.worker(dict(action='policy-survive', index=index, sha=sha, group='policy-survival',
                                            methods=collected, scope_files=[c['file'] for c in self.b.scope['classes']],
                                            scope_classes=[c['class'] for c in self.b.scope['classes']],
                                            excluded_files=sorted(self.excluded_for(collected)),
                                            output=f'results/policy/batches/{index}{suffix}.json', work=f'work/policy-survive/{index}{suffix}'))
            return batch
        for digest in digests:
            self.needed.add((digest,index))
            methods = list(self.catalog[digest].values())
            path = self.path(index,digest)
            def execute():
                unsettled = []
                observations = dict(kept[digest])
                missing = set(self.catalog[digest]) - observations.keys()
                raw = measure() if missing else {}
                for t in raw.get('methods', []):
                    if execution_id(t) != digest or identity(t) not in missing:
                        continue
                    observations[identity(t)] = executed(settle(t, verdicts[digest].get(identity(t)), unsettled), index, self.b.by_index[index]['sha'])
                if set(observations) < set(self.catalog[digest]):
                    raise ValueError('Incomplete policy batch inventory')
                observed = [observations[identity(t)] for t in methods]
                scope = {c['file'] for c in self.b.scope['classes']}
                observed = [{**t, 'message':t.get('message', '')[:4000]} for t in observed]
                if self.b.execution_config['coverage'].get('universe') != 'production':
                    for row in observed:
                        if 'lines' in row:
                            row['lines'] = [line for line in row['lines'] if line[0] in scope]
                complete = all(usable_lines(t) for t in observed)
                # Reasons are derived from the final rows, kept or measured, so a
                # rewrite carries a disagreement or a non-executing remeasure over.
                disagreed = [t for t in observed if t.get('remeasured_state') in ('pass', 'fail') and t['remeasured_state'] != t.get('state')]
                parts = []
                if not complete:
                    unexecuted = [str(t['remeasured_state']) for t in observed if t.get('remeasured_state') not in (None, 'pass', 'fail')]
                    parts.append(raw.get('coverage_reason') or reasons.get(digest, '')
                                 or (f'remeasure did not execute {len(unexecuted)} method(s): '+', '.join(sorted(set(unexecuted))) if unexecuted else 'missing per-test coverage'))
                if disagreed:
                    parts.append(f'remeasure disagreed with the recorded verdict for {len(disagreed)} method(s)')
                write_json(path, dict(index=index, sha=self.b.by_index[index]['sha'], status='evaluated',
                                      coverage_version=COVERAGE_VERSION,
                                      coverage_status='complete' if complete else 'missing',
                                      coverage_reason='; '.join(p for p in parts if p),
                                      methods=observed))
            self.step(f'run-{digest}-{index}', execute, outputs=[path], required_methods=required[digest])
            self.track_missing(index, digest, read_json(path))

    def excluded_for(self, methods):
        """The exclusions that lie under the source roots of a batch (the worker's
        root rule: `source_root`, else the file's folder; compared as resolved paths)."""
        exp = self.b.exp.resolve()
        roots = {(exp/root).resolve() for root in {source_root_of(t) for t in methods}}
        def under_a_root(path):
            # Same test as `is_relative_to` against every root, with one path
            # resolution per exclusion: a batch can span hundreds of roots and
            # the exclusions number in the thousands, at every commit.
            resolved = (exp/path).resolve()
            return resolved in roots or not roots.isdisjoint(resolved.parents)
        return {p for p in self.excluded if under_a_root(p)}

    def track_missing(self, index, digest, saved):
        """List unusable coverage with its reason until a usable retry clears it.
        Marker rows are not measurements in either direction."""
        reason = saved.get('coverage_reason') or 'missing per-test coverage'
        for t in saved.get('methods', []):
            ref = self.catalog[digest].get(identity(t))
            if ref is None or t.get('state') in MARKERS:
                continue
            k = (index, key(ref))
            if usable_lines(t):
                self.missing.pop(k, None)
            else:
                self.missing[k] = reason

    def prefetch(self, indices, digests, *, members):
        """Dispatch a fixed-composition window: every member at every index.

        A regeneration boundary ends the window: fill/reset needs the outcomes
        at the trigger commit before its next composition is known.
        """
        if not digests:
            return
        def job(index, context):
            self.run_index(index, digests, members=members)
            return [read_json(self.path(index,h), {}) for h in sorted(digests)]
        def prepare(index, pending):
            cached = True
            for h in digests:
                prior = read_json(self.path(index,h), {})
                state = read_json(self.b.exp/f'state/policy-run-{h}-{index}.json', {})
                if (state.get('status') != 'completed' or not reusable_run(prior)
                        or unmet_rows(prior, self.required(h, members)) != []):
                    cached = False
            return None,job(index,None) if cached else None
        def completed(index, records):
            for h in sorted(digests):
                self.get(index, h)
            if index not in self.held_indices:
                release_checkout(self.b.exp, self.b.execution_config, index)
        dispatch(indices,self.b.execution_config['runner']['workers']['survive'],prepare,job,completed)

    def get(self, index, digest):
        """Read the record a measuring site wrote; never execute."""
        result = read_json(self.path(index,digest), None)
        if result is None:
            raise ValueError(f'Missing policy run record at index {index} for {digest}')
        if set(self.catalog[digest]) != {identity(t) for t in result['methods']}:
            raise ValueError('Shared run method inventory changed; use --force')
        return result

    def carry(self, index, digest):
        self.needed.add((digest,index))
        path = self.path(index,digest)
        status = 'skipped-untouched' if index in self.b.skipped else 'build-fail'
        self.step(f'run-{digest}-{index}', lambda:write_json(path, dict(index=index, sha=self.b.by_index[index]['sha'],
                  status=status, coverage_version=COVERAGE_VERSION, coverage_status='not-evaluated', methods=[])), outputs=[path])


def source_root_of(test):
    """The worker's root rule (policy_coverage.run, snapshot_compile.filtered_roots)."""
    return test.get('source_root', str(Path(test['file']).parent))


def settle(row, verdict, unsettled):
    """Merge a remeasured row with the verdict the policies evaluated from.

    - no verdict: the row as measured;
    - same state: the measured row (settled);
    - a non-pass verdict, or a pass verdict run again with another outcome: keep
      the verdict and the verdict's message, take the measured lines; the outcome
      stays in `remeasured_state` (a disagreement, or a non-executing remeasure
      whose empty lines `cover` must not read as zero coverage);
    - pass verdict, not executed this time (compile failure, absent): the row
      stays lineless so the index is listed and measured again.
    """
    if verdict is None:
        return row
    state = row.get('state')
    if state == verdict['state'] or verdict['state'] != 'pass' or state in ('pass', 'fail'):
        return {**row, **verdict, 'remeasured_state': state}
    unsettled.append(str(state))
    return {**{k: v for k, v in row.items() if k != 'lines'}, **verdict, 'remeasured_state': state}


def generator_methods(b):
    """Group name -> generation method; developer groups are 'dev'."""
    generators = {g['name']:g['method'] for g in b.config['generators']}
    return {g: generators.get(g, 'dev') for g in b.groups}


def baseline_tests(b):
    methods = generator_methods(b)
    return {g: snapshot(b.path, b.exp, b.frozen[g], group=g, method=methods[g],
                        scope=b.scope['classes'], prefix='results/policy/baseline-sources') for g in b.groups}


def baseline_observations(b, index, group, tests):
    """Copy evaluable baseline rows into policy identities and accounting.

    Legacy observations predate selection tags. They count as executed, but
    supply no new dependency evidence or execution origin for affected carries.
    """
    raw = {r['id']:r for r in b.raw(index,group)['methods']}
    rows = []
    for test in tests:
        row = {**test, **raw[test['origin_id']], 'id':key(test)}
        rows.append(accounted(row))
    return rows


def survive(b, plan, pools, step):
    if b.execution_config['survival'].get('selection') == 'affected':
        from .affected import survive as selected_survive
        return selected_survive(b, plan, pools, step)
    plan = active_plan(b, plan)
    pools = {k:v for k,v in pools.items() if any(p['group'] == k[0] and p['index'] == k[1] for p in plan['pools'])}
    frozen = baseline_tests(b)
    runs = Runs(b, step)
    runs.excluded = screening_exclusions(b.exp, pools, frozen, b.path, generator_methods(b),
                                         round_limits={g['name']:g['rounds']['max'] for g in b.execution_config['generators']})
    for tests in [*frozen.values(), *pools.values()]:
        runs.register(tests)
    policies = {p['name']:p for p in b.options['set']}
    current = {p:{g:segment(1,0,tests,[]) for g,tests in frozen.items()} for p in policies}
    segments = {p:{g:[s] for g,s in gs.items()} for p,gs in current.items()}
    passing = {p:{g:{key(t) for t in s['tests']} for g,s in gs.items()} for p,gs in current.items()}
    points = {p:{(x['group'],x['index']) for x in plan['points'] if x['trigger']==policy['trigger'] and x['index'] is not None and regenerates(b,x['group'],policy)} for p,policy in policies.items()}
    curves = {p:[] for p in policies}; changes = {p:[] for p in policies}
    selection_at = {p:SelectionLedger() for p in policies}
    def row_for(commit, p, event, stats):
        row = {k:commit[k] for k in ('index','sha','date','subject','evaluated')}
        row['event'] = event
        for g in b.groups:
            row.update({g+'_'+k:v for k,v in stats[g].items()})
        curves[p].append(row)
    boundaries = sorted({i for ps in points.values() for _,i in ps})
    runs.held_indices = set(boundaries)
    prefetched_until = -1
    def members():
        # Members policy run records are read for: segment 1 is evaluated from
        # baseline raw records and never reads them.
        return {key(t) for p in policies for s in current[p].values() if s['segment'] > 1 for t in s['tests']}
    for commit in b.curves:
        index = int(commit['index']); evaluable = b.evaluable(index)
        if index > prefetched_until:
            end = next((i for i in boundaries if i >= index),int(b.curves[-1]['index']))
            window_digests = {execution_id(t) for gs in current.values() for s in gs.values() if s['segment'] > 1 for t in s['tests']}
            runs.prefetch([int(c['index']) for c in b.curves if index <= int(c['index']) <= end and b.evaluable(int(c['index']))],
                          window_digests,members=members())
            prefetched_until = end
        before_evaluation = members()
        regenerated = set(); entered = []; boundary_rows = []
        for p, policy in policies.items():
            stats = {}
            for g in b.groups:
                s = current[p][g]; observations = []
                if evaluable:
                    if s['segment'] == 1:
                        observations = baseline_observations(b,index,g,s['tests'])
                    else:
                        observations = assemble(s['tests'], {h:runs.get(index,h) for h in sorted({execution_id(t) for t in s['tests']})})
                if index and not evaluable and s['segment'] > 1:
                    for digest in {execution_id(t) for t in s['tests']}:
                        runs.carry(index,digest)
                selection_at[p].record(index,g,observations)
                passing[p][g], broken, recovered, stats[g] = evaluate(s, passing[p][g], observations, evaluated=evaluable)
                changes[p].extend(state_changes(index,commit['sha'],g,s['segment'],broken,recovered))
            row_for(commit,p,'evaluate',stats)
            triggered = [g for g in b.groups if (g,index) in points[p]]
            if triggered:
                for g in triggered:
                    # Fill keeps the members passing at this commit and replaces the others.
                    s = regenerate(current[p][g],passing[p][g],pools[(g,index)],action=policy['action'],developer=g in b.dev,seed=b.options['fill_seed'],index=index)
                    current[p][g] = s; segments[p][g].append(s); entered.append((p,g))
                    regenerated.update(execution_id(t) for t in s['tests'])
                # The regeneration row follows the boundary measurement below.
                boundary_rows.append((p,stats))
        if regenerated:
            # Every policy has evaluated this commit, so the new compositions are
            # executed once, in one batch across policies and sources, for the
            # coverage of the regeneration commit. Members that entered this
            # commit stay required and keep the rows the window measured here,
            # even without lines (the policies have evaluated this commit from
            # them); only members without a usable row are executed.
            runs.run_index(index,sorted(regenerated),members=before_evaluation|members(),label='regenerate',evaluated=before_evaluation)
            for digest in sorted(regenerated):
                runs.get(index,digest)  # inventory check of the record just written
        observed = {}
        for p,g in entered:
            s = current[p][g]
            observed[p,g] = assemble(s['tests'], {h:runs.get(index,h) for h in {execution_id(t) for t in s['tests']}})
            selection_at[p].record(index,g,observed[p,g])
        for p,stats in boundary_rows:
            for g in b.groups:
                if (p,g) in observed:
                    # A new segment starts from its members' verdicts at the
                    # regeneration commit, not from an assumed pass.
                    s = current[p][g]
                    passing[p][g] = {r['id'] for r in observed[p,g] if r['state'] == 'pass'}
                    _, _, _, stats[g] = evaluate(s,passing[p][g],[],evaluated=False)
                # A segment's first row reports no change; other groups do not
                # report their changes a second time.
                stats[g]['broken'] = stats[g]['recovered'] = 0
            row_for(commit,p,'regenerate',stats)
        release_checkout(b.exp, b.execution_config, index)
    for p in policies:
        directory = b.exp/'results/policy'/p
        ledger = selection_at[p].rows()
        write_json(directory/'selection-counts.json',ledger)
        write_json(directory/'final-summary.json',dict(selection='all',selection_totals=selection_at[p].totals(b.groups),
                         **({'coverage_scope':'production'} if b.execution_config.get('coverage', {}).get('universe') == 'production' else {})))
        write_json(directory/'segments.json', segments[p])
        write_csv(directory/'survival.csv',curves[p],list(curves[p][0]))
        write_csv(directory/'state-changes.csv',changes[p],STATE_CHANGES)
        retire_cumulative(directory)
        missing = []
        for index in sorted({i for i,h in runs.missing}):
            for g, gs in segments[p].items():
                active = [s for s in gs if s['start'] <= index][-1]
                reasons = {runs.missing[index,key(t)] for t in active['tests'] if (index,key(t)) in runs.missing}
                if reasons:
                    missing.append(dict(index=index,sha=b.by_index[index]['sha'],group=g,reason='; '.join(sorted(reasons))))
        write_csv(directory/'coverage-missing.csv',missing,['index','sha','group','reason'])
    write_json(b.exp/'results/policy/needed-runs.json',[dict(execution_hash=h,index=i) for h,i in sorted(runs.needed)])


# Subdirectories a generator writes beside its kept tests that are never
# helper sources. KTester's repair loop keeps every attempt under
# `<test_classes>/temp/` (KTester code/procedure/post_process.py), hundreds of
# files per pool, some of them unparsable.
GENERATOR_SCRATCH_DIRS = ('temp',)


def screening_exclusions(exp, pools, frozen=None, baseline=None, methods=None, baseline_prefix="results/policy/baseline-sources", *, round_limits=None):
    """Calculate exclusions and publish their summary at a measuring site."""
    excluded, summary = screening_exclusion_details(exp, pools, frozen, baseline, methods, baseline_prefix, round_limits=round_limits)
    write_json(exp/'results/policy/excluded-sources.json', summary)
    return excluded


def screening_exclusion_details(exp, pools, frozen=None, baseline=None, methods=None, baseline_prefix="results/policy/baseline-sources", *, round_limits=None):
    """Exclude rejected test candidates and generator scratch files from policy jobs.

    `pools` maps (group, index) to the pool's tests; `frozen` maps a group to its
    frozen snapshot under `results/policy/baseline-sources`, whose screening
    records live in the `baseline` experiment; `methods` maps a group to its
    generation method and is required with `frozen`. Developer groups (`dev`)
    get no scratch scan in either tree: a developer test tree may have a `temp`
    package of its own. Unscreened siblings that never were candidates (support
    classes, providers, package subdirectories) stay available to javac and the
    helper inventory; a candidate without a kept method is excluded whether or
    not it compiled.
    Scratch subtrees are excluded because a snapshot copies every sibling of a
    kept test: without this the whole-root compile fails at every index and an
    unparsable attempt can abort the per-file fallback. Pool artifacts on disk
    and their stored hashes are not modified. Return exclusions and their
    per-tree summary without writing either; the measuring caller publishes it.
    """
    if (pools or frozen) and methods is None:
        raise ValueError('screening_exclusions: methods (group -> generation method) is required')
    methods = methods or {}
    for group in {g for g, _ in pools} | set(frozen or {}):
        if group not in methods:
            raise ValueError(f'screening_exclusions: no generation method for group {group}')
    excluded = set(); summary = {}
    def collect(label, group, records_root, snapshot_root, tests):
        kept = {(exp/t['file']).resolve() for t in tests}
        rejected = set()
        from ..importer import rounds
        def candidates():
            for directory in rounds(records_root/'generated'/group, (round_limits or {}).get(group)):
                counted = read_json(directory/'population.json')
                if counted is not None:
                    yield from (r['file'] for r in counted['files'])
                else:
                    # A round counted before the population record existed
                    # lists its candidates in its screening records.
                    yield from (read_json(p).get('file') for p in (directory/'validation').glob('*.json'))
        for candidate in candidates():
            # Every counted file is a generated test candidate. One without a
            # kept method is excluded even when it compiled at generation time: a
            # candidate whose tests the generator commented out still breaks the
            # whole-root compile, and the selected-and-helpers retry, once the
            # API it was written against changes (json-schema-validator commit 11
            # lost every carried KTester method this way).
            if candidate and (snapshot_root/candidate).resolve() not in kept:
                rejected.add((snapshot_root/candidate).resolve())
        scratch = set()
        if methods.get(group) != 'dev':
            for source_root in {(exp/t['source_root']).resolve() for t in tests if t.get('source_root')}:
                for name in GENERATOR_SCRATCH_DIRS:
                    scratch.update(p.resolve() for p in (source_root/name).rglob('*.java'))
            scratch -= kept
        for p in rejected | scratch:
            excluded.add(str(p.relative_to(exp.resolve())))
        summary[label] = dict(kept=len(kept), rejected=len(rejected), scratch=len(scratch))
    for (group, index), tests in pools.items():
        root = exp/f'results/policy/pools/{group}/{index}'
        collect(f'{group}/{index}', group, root, root, tests)
    for group, tests in (frozen or {}).items():
        if tests and baseline is not None and methods.get(group) != 'dev':
            collect(f'{group}/t', group, Path(baseline), exp/baseline_prefix, tests)
    return excluded, summary
