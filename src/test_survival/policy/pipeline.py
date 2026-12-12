"""Policy transactions, resumability and background execution."""
import hashlib
import os
from pathlib import Path
import shutil
import time
import traceback

from ..config import ConfigError, canonical_hash, load, result_inputs, test_jvm_tiers
from ..display import UTC_DISPLAY
from ..io import logical_glob, resolve_path, atomic_text, now, read_csv, read_json, write_json
from ..log_progress import run_logging
from ..pipeline import PipelineError, run_lock, run_session, launch_background, process_alive
from .baseline import Baseline
from .config import COVERAGE_VERSION, digest_options, digest_plan, active_plan, reusable_run
from . import plan as planning
from .progress import LiveProgress, description

STEPS = ('pools','survive','cover','report')


class Steps:
    def __init__(self, baseline, plan, progress=None):
        self.b = baseline
        self.progress = progress
        inputs = dict(evidence_version=3, config=result_inputs(baseline.execution_config), policies=digest_options(baseline.options), plan=digest_plan(plan),
                      frozen=baseline.frozen, survival=baseline.curves)
        # Policy rows are measured by the same batch JVMs as the baseline's. Their
        # JIT profile is part of the evidence, so steps recorded under one profile
        # are refused under another. The default adds no key: its steps stay valid.
        if test_jvm_tiers() != 'default':
            inputs['test_jvm'] = dict(tiers=test_jvm_tiers())
        self.digest = canonical_hash(inputs)

    def baseline_coverage(self):
        digests = {}
        for name in ('changed-lines.csv', 'coverage-total.csv'):
            path = resolve_path(self.b.path/'results'/name)
            digests[name] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        return digests

    def pool_complete(self, output):
        from ..generators.ktester_tool import verified_archives
        root = output.parent
        group = next((g for g in self.b.execution_config['generators']
                      if g['name'] == root.parent.name and g['method'] == 'ktester'), None)
        if group is None or read_json(root/'population/scope.json', {}).get('m') == 0:
            return True
        return verified_archives(root/'generated'/group['name'], group['rounds']['max'])

    def __call__(self, name, action, *, outputs=(), required_methods=None):
        path = self.b.guard(self.b.exp/f'state/policy-{name}.json')
        prior = read_json(path, {})
        if prior and prior.get('config_hash') != self.digest:
            raise ConfigError('Policy inputs changed; use --force to rebuild policy evidence')
        # Upgrade aggregate steps without rebuilding pools or valid run records.
        # Revision 6 judges every segment member at every evaluated commit.
        revision = dict(coverage_version=COVERAGE_VERSION, regenerate_developer=self.b.options.get('regenerate_developer', True), survive=6)
        revision['developer'] = {p['name']:p.get('developer', 'regenerate' if self.b.options.get('regenerate_developer', True) else 'keep') for p in self.b.options['set']}
        if name in ('cover', 'report'):
            # Reference groups and segments before a regeneration copy the baseline's
            # coverage: a baseline repair that fills a cell must reach these aggregates.
            revision['baseline_coverage'] = self.baseline_coverage()
        fresh = True
        if name.startswith('run-'):
            fresh = all(reusable_run(read_json(p, {}), required_methods=required_methods) for p in outputs)
        elif name.startswith('pool-') and outputs and prior.get('status') == 'completed':
            fresh = self.pool_complete(outputs[0])
            if not fresh:
                for downstream in ('survive', 'cover', 'report'):
                    (self.b.exp/f'state/policy-{downstream}.json').unlink(missing_ok=True)
        elif name == 'pools':
            fresh = all(p.exists() and self.pool_complete(p) for p in outputs)
        elif name in ('survive', 'cover', 'report'):
            fresh = prior.get('revision') == revision
            if name == 'survive' and fresh:
                missing = [self.b.exp/f'results/policy/{p["name"]}/coverage-missing.csv' for p in self.b.options['set']]
                fresh = all(p.exists() and not read_csv(p) for p in missing)
                if fresh and self.b.execution_config['survival'].get('selection') == 'affected':
                    from .affected import records_complete
                    fresh = records_complete(self.b)
        if prior.get('status') == 'completed' and fresh:
            if not all(p.exists() for p in outputs):
                raise PipelineError('Completed policy evidence is missing; restore it or use --force: '+name)
            if self.progress:
                self.progress.event(name, 'already completed; skipped')
            return
        if name == 'survive':
            # A later repair may change coverage without changing survival.
            # Rebuild downstream aggregates even when the revision is unchanged.
            for downstream in ('cover', 'report'):
                (self.b.exp/f'state/policy-{downstream}.json').unlink(missing_ok=True)
        error_path = self.b.guard(self.b.exp/f'state/policy-{name}-error.txt')
        error_path.unlink(missing_ok=True)
        record = dict(status='running', revision=revision, config_hash=self.digest, started=now(), pid=os.getpid(),
                      outputs=[str(p.relative_to(self.b.exp)) for p in outputs])
        write_json(path, record)
        if self.progress:
            self.progress.event(name, 'started', running=True)
        try:
            action()
        except BaseException as exc:
            atomic_text(error_path, traceback.format_exc())
            write_json(path, {**record,'status':'failed','finished':now(), 'error':str(error_path)})
            if self.progress:
                self.progress.event(name, f'failed ({type(exc).__name__}); see {error_path}')
            raise
        write_json(path, {**record,'status':'completed','finished':now()})
        if self.progress:
            self.progress.event(name, 'completed')


def verify_baseline_trees(baseline, *, record):
    from ..frozen_tree import verify_existing_tree
    verify_existing_tree(baseline.path/'dev/src-test-t', record=False)
    verify_existing_tree(baseline.exp/'results/policy/baseline-sources/dev/src-test-t', record=record)


def run(exp, config, until='report', force=False, lock_fd=None, *, display=UTC_DISPLAY, keep_work=False, resend_interrupted=False, no_progress=False):
    config.keep_work = keep_work
    b = Baseline(exp,config)  # Validate the read-only boundary before creating lock/state files.
    with (run_lock(b.exp, lock_fd), run_session(b.exp, resend_interrupted=resend_interrupted),
          run_logging(b.exp, no_progress=no_progress) as logs, LiveProgress(b.exp, display=display, logs=logs) as progress):
        verify_baseline_trees(b, record=True)
        if force:
            root = b.exp/'results/policy'
            if root.exists():
                archive = b.exp/'work/policy-history'/now().replace(':','-')
                archive.parent.mkdir(parents=True,exist_ok=True)
                shutil.move(root,archive)
            for path in (b.exp/'state').glob('policy-*.json'):
                path.unlink()
            for path in (b.exp/'state').glob('policy-*-error.txt'):
                path.unlink()
            # Adapter result caches are beneath this experiment, never the baseline.
            for path in logical_glob(b.exp/'results/raw', '*-policy-*.json'):
                resolve_path(path).unlink()
                path.unlink(missing_ok=True)
            directory = b.exp/'results/policy-coverage'
            if directory.exists():
                shutil.rmtree(directory)
        plan = planning.run(b.exp,config)
        step = Steps(b,plan,progress)
        from . import pools, execute, cover, report
        built = {}
        effective = active_plan(b, plan)
        pool_outputs = [b.exp/f'results/policy/pools/{p["group"]}/{p["index"]}/pool.json' for p in effective['pools']]
        write_json(b.exp/'results/policy/active-plan.json', effective)
        pool_action_ran = False
        def build():
            nonlocal pool_action_ran
            pool_action_ran = True
            built.update(pools.run(b,plan,step))
        step('pools',build,outputs=pool_outputs)
        if not pool_action_ran:
            built = pools.run(b,plan,step)  # Emit each completed active pool's skip event.
        if until == 'pools':
            return
        names = [p['name'] for p in b.options['set']]
        step('survive',lambda:execute.survive(b,plan,built,step),outputs=[b.exp/f'results/policy/{p}/survival.csv' for p in names])
        from ..work import cleanup_stage
        cleanup_stage(b.exp, b.execution_config, 'policy-survive')
        if until == 'survive':
            return
        coverage_outputs = [b.exp/f'results/policy/{p}/coverage-total.json' for p in names]
        if b.execution_config['coverage'].get('universe') == 'production':
            coverage_outputs.extend(b.exp/f'results/policy/{p}/coverage-total.{ext}'
                                    for p in ['none', *names] for ext in ('csv', 'md'))
        step('cover',lambda:cover.run(b,step),outputs=coverage_outputs)
        if until == 'cover':
            return
        step('report',lambda:report.run(b),outputs=[b.exp/'results/policy/summary.csv',b.exp/'results/policy/consistency.md'])
        from ..work import finish_checkouts, finish_work
        finish_checkouts(b.exp, b.execution_config)
        finish_work(b.exp, b.execution_config)


def background(exp, config, until, force, keep_work=False, resend_interrupted=False, no_progress=False):
    b = Baseline(exp,config)
    verify_baseline_trees(b, record=False)
    arguments = ['policy','run',str(b.exp),'--until',until]
    if force:
        arguments.append('--force')
    if keep_work:
        arguments.append('--keep-work')
    if resend_interrupted:
        arguments.append('--resend-interrupted')
    if no_progress:
        arguments.append('--no-progress')
    return launch_background(b.exp, arguments, log_name='policy-background.log')


def status(exp,config, *, display=UTC_DISPLAY):
    # Saved policy state remains readable if a historical baseline config moved.
    # Execution still requires Baseline validation in run/plan.
    return _status(Path(exp).expanduser().resolve(), display=display)


def _status(exp, *, display):
    records = [(p.name,read_json(p)) for p in sorted((exp/'state').glob('policy-*.json'))]
    lines = []
    alive = {}
    for filename, record in records:
        name = filename.removeprefix('policy-').removesuffix('.json')
        state = record.get('status', 'background')
        if state == 'running':
            pid = record.get('pid')
            if pid not in alive:
                alive[pid] = process_alive(pid)
            if not alive[pid]:
                state = 'interrupted'
        progress = description(exp, name, {**record, 'status':state})
        error = f'; see {record["error"]}' if record.get('error') else ''
        lines.append(f'{filename}: {state}{error} | {progress.render(display)}')
    return '\n'.join(lines) or 'No policy steps recorded'


def watch(exp, config, *, display=UTC_DISPLAY):
    exp = Path(exp).expanduser().resolve()
    try:
        while True:
            run = read_json(exp/'state/run.json', {})
            print(_status(exp, display=display), flush=True)
            if run.get('status') != 'running' or not process_alive(run.get('pid')):
                break
            time.sleep(5)
    except KeyboardInterrupt:
        pass


def command(args, *, display=UTC_DISPLAY):
    config = load(args.exp_dir)
    if args.policy_command == 'plan':
        b = Baseline(args.exp_dir,config)
        with run_lock(b.exp):
            plan = planning.run(args.exp_dir,config)
        print(f'{len(plan["pools"])} distinct pools; {args.exp_dir}/results/policy/plan.md')
    elif args.policy_command == 'status':
        if args.watch:
            watch(args.exp_dir,config,display=display)
        else:
            print(status(args.exp_dir,config,display=display))
    elif args.background:
        pid, log = background(args.exp_dir, config, args.until, args.force, keep_work=args.keep_work,
                              resend_interrupted=args.resend_interrupted, no_progress=args.no_progress)
        print(f'PID {pid}; log {log}')
    else:
        if args.ready_fd is not None:
            try:
                if os.read(args.ready_fd, 1) != b'1':
                    raise PipelineError('Background startup was interrupted')
            finally:
                os.close(args.ready_fd)
        run(args.exp_dir, config, args.until, args.force, args.lock_fd, display=display,
            keep_work=args.keep_work, resend_interrupted=args.resend_interrupted, no_progress=args.no_progress)
