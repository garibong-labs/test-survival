"""Stage transactions, resumability, and exclusive foreground/background runs."""
from contextlib import contextmanager, nullcontext
import fcntl
import importlib
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

from .config import STAGES, stage_hash, legacy_stage_hash
from .frozen_tree import verify_existing_tree
from .io import atomic_text, now, read_json, write_json
from .model.calls import active_calls, admission_lock
from .progress import describe, description
from .log_progress import for_experiment, run_logging
from .display import load_display_settings
from .lifecycle import process_identity, freeze_workers, terminate_workers, cleanup_containers


class PipelineError(RuntimeError):
    pass


def log(exp, message, config=None, *, display=None, refresh=False):
    from .panel import notify, active_display
    display = display or active_display(exp) or load_display_settings()
    stamp = now()
    progress = None
    stage = message.partition(':')[0]
    if config is not None and stage in (*STAGES, 'range-builds'):
        exp = Path(exp).resolve()
        progress = for_experiment(exp).get((exp, stage), lambda: description(exp, stage, config), refresh=refresh)
    write_log_line(exp, stamp, message, display, progress)
    notify(exp)


def write_log_line(exp, stamp, message, display, progress):
    from .panel import OUTPUT_LOCK
    saved_message = shown_message = message
    if progress is not None:
        saved_message += ' | ' + progress.render()
        shown_message += ' | ' + progress.render(display)
    line = f'{stamp} {saved_message}'
    with OUTPUT_LOCK:
        print(f'{display.timestamp(stamp)} {shown_message}', flush=True)
        path = Path(exp) / 'state/log.txt'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a') as stream:
            stream.write(line + '\n')


def process_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    result = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True)
    return bool(result.stdout.strip()) and not result.stdout.strip().startswith('Z')


@contextmanager
def run_lock(exp, inherited_fd=None, *, stopping=False):
    state = Path(exp) / 'state'
    state.mkdir(parents=True, exist_ok=True)
    fd = inherited_fd if inherited_fd is not None else os.open(state / 'run.lock', os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic()+5 if stopping else 0
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise PipelineError('An experiment run is already alive; refusing a second run') from exc
                time.sleep(.05)
        if not stopping and (state/'stopping.json').exists():
            raise PipelineError('Stop cleanup is incomplete; retry survival stop before resuming')
        yield fd
    finally:
        # close, not LOCK_UN: background children may share this open description.
        os.close(fd)


def invalidate(exp, start):
    for later in STAGES[STAGES.index(start)+1:]:
        path = Path(exp) / 'state' / f'{later}.json'
        record = read_json(path)
        if record and record['status'] == 'completed':
            record.update(status='pending', notes=f'Invalidated by {start}')
            write_json(path, record)


def stop(exp, *, wait=300, display=None):
    display = display or load_display_settings()
    exp = Path(exp).resolve()
    if not (exp/'state/run.json').exists():
        raise PipelineError('No running experiment recorded in state/run.json')
    with (exp/'state/stop.lock').open('a') as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise PipelineError('An experiment stop is already in progress') from exc
        # If no run owns the flock, hold it while recovering stale state. If a
        # run owns it, verify its identity before installing the resume barrier.
        with (exp/'state/run.lock').open('a') as gate:
            try:
                fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
                idle = True
            except BlockingIOError:
                idle = False
            return _stop(exp, idle=idle, wait=wait, display=display)


def _stop(exp, *, idle, wait, display):
    run_path = exp/'state/run.json'
    record = read_json(run_path, {})
    pending_path = exp/'state/stopping.json'
    pending = read_json(pending_path)
    if record.get('status') != 'running' and pending is None:
        raise PipelineError('No running experiment recorded in state/run.json')
    pid = record.get('pid')
    if type(pid) is not int or pid <= 1 or pid == os.getpid():
        raise PipelineError('Refusing invalid run PID in state/run.json')
    live = process_identity(pid)
    if live and not record.get('identity'):
        raise PipelineError('Run has no saved process identity; refusing to signal an unverified PID')
    if not idle and (not live or live != record.get('identity')):
        raise PipelineError('Run lock is held by an unverified process; refusing stale-state recovery')
    # A mismatched live identity is a reused PID, not an experiment process.
    # Its signal is skipped, while stale experiment resources can be recovered.
    if pending and pending['run'].get('run_id') != record.get('run_id'):
        raise PipelineError('Run changed during stop cleanup; state retained')
    stages = [*STAGES, 'range-builds', *[p.stem for p in (exp/'state').glob('policy-*.json')]]
    pending = pending or dict(run=record, processes=[], stages={
        stage: state.get('started') for stage in stages
        if (state := read_json(exp/'state'/f'{stage}.json', {})).get('status') == 'running'})
    # A retry may find workers already frozen, including one holding the
    # model lock. The durable barrier already closed admission in that case.
    freezing = bool(pending['processes'])
    with nullcontext() if freezing else admission_lock(exp):
        if read_json(run_path, {}).get('run_id') != record.get('run_id'):
            raise PipelineError('Run changed before stop; new run state retained')
        write_json(pending_path, pending)
        ledgers = active_calls(exp, record.get('run_id'))
    try:
        if ledgers and wait and not freezing and live and live == record.get('identity'):
            deadline = time.monotonic() + wait
            log(exp, f'Waiting up to {wait:g}s for {len(ledgers)} in-flight native model call(s)', display=display)
            while any(not (path/'run.json').is_file() for path in ledgers):
                remaining = deadline - time.monotonic()
                if remaining <= 0 or process_identity(pid) != live:
                    break
                time.sleep(min(.1, remaining))
        targets = freeze_workers(exp, record, pending)
        terminate_workers(targets)
        finished_calls = sum((path/'run.json').is_file() for path in ledgers)
        log(exp, f'Native model calls: {finished_calls} finished during stop, '
                 f'{len(ledgers) - finished_calls} still in flight at termination', display=display)
        # Keep a durable resume barrier until both host workers and containers
        # are confirmed gone, even after the coordinator releases its flock.
        with nullcontext() if idle else run_lock(exp, stopping=True):
            current = read_json(run_path, {})
            if (current.get('pid'), current.get('run_id')) != (pid, record.get('run_id')):
                raise PipelineError('Run changed while stopping; new run state retained')
            cleanup_containers(exp, record)
            finished = now()
            for stage in [*STAGES, 'range-builds', *(p.stem for p in (exp/'state').glob('policy-*.json'))]:
                path = exp/'state'/f'{stage}.json'
                state = read_json(path, {})
                if state.get('status') == 'running' or (stage in pending.get('stages', {}) and state.get('started') == pending['stages'][stage]):
                    state.update(status='failed', finished=finished, notes='stopped by user')
                    write_json(path, state)
            current.update(status='failed', finished=finished, notes='stopped by user')
            write_json(run_path, current)
            pending_path.unlink()
            log(exp, f'stopped process {pid}: stopped by user', display=display)
    except Exception as exc:
        raise PipelineError(f'Stop cleanup incomplete; resume blocked. Retry survival stop: {exc}') from exc
    return pid


JAVASCRIPT_STAGES = ('prepare', 'scope', 'generate', 'survive', 'cover')


def default_handler(stage):
    return importlib.import_module(f'test_survival.stages.{stage}').run


def language_handler(stage, config):
    """JavaScript projects have their own measuring stages; report is shared."""
    if config['project']['language'] == 'javascript' and stage in JAVASCRIPT_STAGES:
        return importlib.import_module(f'test_survival.js.stages.{stage}').run
    return default_handler(stage)


def run(exp, config, *, until=None, stage=None, force=False, group=None, handlers=None, locked=False, no_panel=False, no_progress=False, display=None, keep_work=False, resend_interrupted=False):
    config.keep_work = keep_work
    display = display or load_display_settings()
    exp = Path(exp).resolve()
    if not locked:
        with run_lock(exp):
            return run(exp, config, until=until, stage=stage, force=force, group=group, handlers=handlers, locked=True, no_panel=no_panel, no_progress=no_progress, display=display, keep_work=keep_work, resend_interrupted=resend_interrupted)
    if stage and until:
        raise PipelineError('--stage and --until are mutually exclusive')
    if group and stage != 'generate':
        raise PipelineError('--group requires --stage generate')
    if group and group not in [g['name'] for g in config['generators']]:
        raise PipelineError('--group must name a configured generator')
    selected = (stage,) if stage else STAGES[:STAGES.index(until)+1] if until else STAGES
    for current in STAGES:
        saved = read_json(exp/'state'/f'{current}.json', {})
        if (saved.get('status') == 'completed' and saved.get('config_hash') != stage_hash(config, current)
                and saved.get('config_hash') == legacy_stage_hash(config, current)):
            raise PipelineError('Legacy stage hashes detected; run survival rehash <exp-dir> before resuming')
    if stage:
        for earlier in STAGES[:STAGES.index(stage)]:
            previous = read_json(exp / 'state' / f'{earlier}.json', {})
            if previous.get('status') != 'completed' or previous.get('config_hash') != stage_hash(config, earlier):
                raise PipelineError(f'{stage} requires completed, current stage {earlier}')
            # A batch stage is keyed by more than its configuration (the JIT profile
            # of its test JVMs among them). A full run revisits such a stage; a
            # single stage must not build on rows of another measurement. Rows of
            # this one whose coverage is unavailable stay usable: cover reports the gap.
            if config['survival'].get('execution') == 'batch' and handlers is None and earlier == 'survive' and config['project']['language'] == 'java':
                from .stages.batch import stage_evidence_current
                if not stage_evidence_current(exp, config, earlier):
                    raise PipelineError(f'{stage} requires completed, current stage {earlier}: its batch records are not of the current measurement; run --stage {earlier} first')
    from .panel import LiveProgress
    with run_logging(exp, no_progress=no_progress), LiveProgress(exp, config, disabled=no_panel, display=display):
        return _run(exp, config, selected=selected, force=force, group=group, handlers=handlers, resend_interrupted=resend_interrupted)


@contextmanager
def run_session(exp, *, resend_interrupted=False):
    """Publish the coordinator identity shared by ordinary and policy stages."""
    run_path = exp / 'state/run.json'
    record = read_json(run_path, {})
    log_path = record.get('log') if record.get('pid') == os.getpid() and record.get('status') == 'running' else str(exp / 'state/log.txt')
    identity = process_identity(os.getpid())
    if identity is None:
        raise PipelineError('Could not establish the run process identity')
    same_run = record.get('pid') == os.getpid() and record.get('identity') == identity and record.get('status') == 'running'
    run_id = (record.get('run_id') if same_run else None) or uuid4().hex
    if resend_interrupted:
        record['resend_interrupted'] = True
    else:
        record.pop('resend_interrupted', None)
    record.update(pid=os.getpid(), identity=identity, run_id=run_id, log=log_path, status='running', started=now(), finished=None)
    write_json(run_path, record)
    try:
        yield record
        record.update(status='completed', finished=now())
    except BaseException:
        record.update(status='failed', finished=now())
        raise
    finally:
        write_json(run_path, record)


def _run(exp, config, *, selected, force=False, group=None, handlers=None, resend_interrupted=False):
    completed = []
    # Java-only bookkeeping (deferred Maven builds, batch evidence keys, KTester
    # archives, work-folder cleanup) is skipped for JavaScript projects.
    java = config['project']['language'] == 'java'
    with run_session(exp, resend_interrupted=resend_interrupted):
        verify_existing_tree(exp/'dev/src-test-t')
        for current in selected:
            path = exp / 'state' / f'{current}.json'
            digest = stage_hash(config, current)
            previous = read_json(path, {})
            if current in ('survive', 'cover', 'report') and handlers is None and java:
                from .stages.prepare import finish_deferred_builds
                finish_deferred_builds(exp, config)
            batch_current = True
            if java and config['survival'].get('execution') == 'batch' and previous.get('status') == 'completed' and previous.get('config_hash') == digest and handlers is None:
                from .stages.batch import stage_complete
                batch_current = stage_complete(exp, config, current)
                if current == 'cover':
                    from .stages.cover import projections_current
                    batch_current = projections_current(exp, config)
            unverified = set()
            if current == 'generate' and handlers is None and java:
                from .generators.ktester_tool import verified_archives
                unverified = {g['name'] for g in config['generators'] if g['method'] == 'ktester'
                              and not verified_archives(exp/'generated'/g['name'], g['rounds']['max'])}
                batch_current = batch_current and not unverified
            if batch_current and not force and previous.get('status') == 'completed' and previous.get('config_hash') == digest:
                log(exp, f'{current}: already completed; skipped', config, refresh=True)
                if handlers is None and java:
                    from .work import cleanup_stage
                    cleanup_stage(exp, config, current)
                continue
            invalidate(exp, current)
            state = dict(status='running', config_hash=digest, started=now(), finished=None, notes='')
            if current == 'prepare' and previous.get('dev_baseline'):
                state['dev_baseline'] = previous['dev_baseline']
            if current == 'generate':
                hashes = dict(previous.get('group_hashes', {}))
                all_current = previous.get('status') == 'completed' and previous.get('config_hash') == digest
                for g in config['generators']:
                    name = g['name']
                    if name in unverified:
                        hashes.pop(name, None)
                    elif all_current or hashes.get(name) == legacy_stage_hash(config, 'generate', name):
                        hashes[name] = stage_hash(config, 'generate', name)
                state['group_hashes'] = hashes
                if group:
                    state['group'] = group
            write_json(path, state)
            if current == 'prepare' and handlers is None and java:
                range_state = exp/'state/range-builds.json'
                if 'survive' not in selected:
                    write_json(range_state, dict(status='deferred'))
                elif range_state.exists():
                    # Keep policy readers gated if an eager prepare retry fails.
                    write_json(range_state, dict(status='in-prepare'))
            log(exp, f'{current}: started', config)
            try:
                handler = handlers[current] if handlers is not None else default_handler(current) if java else language_handler(current, config)
                summary = handler(exp, config, group=group, force=force) if current == 'generate' and handlers is None else handler(exp, config, group=group) if group else handler(exp, config)
            except BaseException as exc:
                # Always leave a concrete diagnostic, including failures before
                # the stage has created its first evidence file. Keep it off stdout.
                error_path = exp/'state'/f'{current}-error.txt'
                atomic_text(error_path, f'{type(exc).__name__}: {exc}\n')
                state.update(status='failed', finished=now(), notes=f'{type(exc).__name__}; see {error_path.relative_to(exp)}')
                write_json(path, state)
                log(exp, f'{current}: failed ({type(exc).__name__}); see {error_path}', config, refresh=True)
                raise
            state.update(status='completed', finished=now(), notes=summary or f'{current} completed')
            if current == 'generate' and group and handlers is None:
                hashes = dict(state.get('group_hashes', {}))
                hashes[group] = stage_hash(config, 'generate', group)
                if not java:
                    # Another group's saved rounds may no longer end its generation.
                    from .js.stages.generate import unfinished
                    for name in unfinished(exp, config):
                        hashes.pop(name, None)
                state['group_hashes'] = hashes
                if any(hashes.get(g['name']) != stage_hash(config, 'generate', g['name']) for g in config['generators']):
                    state['status'] = 'pending'
            if current == 'generate' and not group and handlers is None:
                state['group_hashes'] = {g['name']: stage_hash(config, 'generate', g['name']) for g in config['generators']}
            write_json(path, state)
            log(exp, f'{current}: {state["notes"]}', config, refresh=True)
            if handlers is None and state['status'] == 'completed' and java:
                from .work import cleanup_stage
                cleanup_stage(exp, config, current)
            completed.append(current)
        if handlers is None and java and all(read_json(exp/'state'/f'{stage}.json', {}).get('status') == 'completed'
                                    and read_json(exp/'state'/f'{stage}.json', {}).get('config_hash') == stage_hash(config, stage)
                                    for stage in STAGES):
            from .work import finish_checkouts, finish_work
            finish_checkouts(exp, config)
            finish_work(exp, config)
        return completed


def background(exp, *, until=None, stage=None, force=False, group=None, keep_work=False, resend_interrupted=False, no_progress=False):
    exp = Path(exp).resolve()
    verify_existing_tree(exp/'dev/src-test-t', record=False)
    arguments = ['run', str(exp)]
    for option, value in [('--until', until), ('--stage', stage), ('--group', group)]:
        if value:
            arguments.extend([option, value])
    if force:
        arguments.append('--force')
    if keep_work:
        arguments.append('--keep-work')
    if resend_interrupted:
        arguments.append('--resend-interrupted')
    if no_progress:
        arguments.append('--no-progress')
    return launch_background(exp, arguments)


def launch_background(exp, arguments, log_name='background.log'):
    """Hand off the lock only after the child's run identity has been published."""
    with run_lock(exp) as fd:
        ready_read, ready_write = os.pipe()
        command = [sys.executable, '-m', 'test_survival.cli', *arguments, '--lock-fd', str(fd), '--ready-fd', str(ready_read)]
        path = exp/'state'/log_name
        try:
            with path.open('a') as stream:
                child = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                         start_new_session=True, pass_fds=(fd, ready_read))
        except BaseException:
            os.close(ready_write)
            raise
        finally:
            os.close(ready_read)
        try:
            write_json(exp/'state/run.json', dict(pid=child.pid, identity=process_identity(child.pid), run_id=uuid4().hex,
                                                 log=str(path), status='running', started=now()))
            os.write(ready_write, b'1')
        finally:
            os.close(ready_write)
        return child.pid, path


def status(exp, config, *, display=None):
    display = display or load_display_settings()
    exp = Path(exp)
    rows = []
    for stage in STAGES:
        state = read_json(exp / 'state' / f'{stage}.json', {})
        label = state.get('status', 'pending')
        if label == 'completed' and state.get('config_hash') != stage_hash(config, stage):
            label = 'stale'
        rows.append(f'{stage:10} {label} | {describe(exp, stage, config, display=display)}')
    range_state = read_json(exp/'state/range-builds.json', {})
    if range_state.get('status') in ('running', 'failed'):
        rows.append(f'range-builds {range_state["status"]} | {describe(exp, "range-builds", config, display=display)}')
    active = read_json(exp / 'state/run.json', {})
    bg = read_json(exp / 'state/background.json', {})
    if active.get('status') == 'running':
        rows.append(f'Process {active.get("pid")}: {"alive" if process_alive(active.get("pid")) else "stopped"}')
    elif bg and process_alive(bg.get('pid')):
        rows.append(f'Process {bg["pid"]}: alive')
    from .denominators import denominator_counts
    denominators = denominator_counts(exp, config)
    if denominators is not None:
        from .config import execution_groups
        denominators = execution_groups(config, denominators)
        from .denominators import frozen_counts, passing_at_t, PASSING_AT_T
        if (exp/PASSING_AT_T).exists():
            frozen = execution_groups(config, frozen_counts(exp, config))
            rows.append('Frozen methods: ' + ', '.join(f'{g}={n}' for g, n in frozen.items()))
            # The counts below are of the population survive last ran, which is
            # another one while survive is pending after a generation.
            before = '' if passing_at_t(exp, config) is not None else ', of the methods frozen when survive last ran'
            rows.append(f'Passing at t (denominators{before}): ' + ', '.join(f'{g}={n}' for g, n in denominators.items()))
        else:
            rows.append('Denominators: ' + ', '.join(f'{g}={n}' for g, n in denominators.items()))
    survival = exp / 'results/survival.csv'
    if survival.exists():
        from .io import read_csv
        records = read_csv(survival)
        if records:
            # The file of the removed cumulative rule has no `<group>_broken` column;
            # its count is not the number passing at that index.
            cumulative = not any(k.endswith('_broken') for k in records[-1])
            rows.append(('Never failed up to the last index (cumulative rule, not measured by this tool): ' if cumulative
                         else 'Passing at the last index: ')
                        + ', '.join(f'{k[:-6]}={v}' for k, v in records[-1].items() if k.endswith('_alive')))
    path = exp / 'state/log.txt'
    if path.exists():
        lines = path.read_text().splitlines()
        if lines:
            rows.append('Last log: ' + display.log_line(lines[-1]))
    return '\n'.join(rows)


def rehash(exp, config):
    """Migrate only completed-stage config_hash fields; never bless pending work."""
    exp = Path(exp).resolve()
    if not (exp/'state').is_dir():
        raise PipelineError('No stage state to rehash')
    # A lock inode is permanent once published. Never create/delete a transient
    # guard: a process could already hold an open descriptor to that inode.
    try:
        fd = os.open(exp/'state/run.lock', os.O_RDWR)
    except FileNotFoundError as exc:
        raise PipelineError('rehash requires the existing state/run.lock from an experiment run') from exc
    with run_lock(exp, fd):
        updates = []
        for stage in STAGES:
            path = exp/'state'/f'{stage}.json'
            state = read_json(path, {})
            if state.get('status') == 'completed':
                digest = stage_hash(config, stage)
                if state.get('config_hash') != digest:
                    if state.get('config_hash') == legacy_stage_hash(config, stage):
                        updates.append((path, {**state, 'config_hash': digest}))
                    else:
                        print(f'{stage}: configuration changed after that stage completed; config_hash left unchanged')
        for path, state in updates:
            write_json(path, state)
    return len(updates)
