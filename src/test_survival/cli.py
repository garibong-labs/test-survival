"""The survival command-line entry point."""
import argparse
import math
import os
from importlib.resources import files
from pathlib import Path
import sys

from .config import ConfigError, STAGES, load
from .frozen_tree import FrozenTreeMismatch, verify_existing_tree
from .model.openrouter import InterruptedModelCall
from .io import read_json
from .pipeline import PipelineError, background, run, run_lock, status, stop
from .display import DisplayConfigError, UTC_DISPLAY, load_display_settings
from .archive import ArchiveError, archive, archived_status


def wait_seconds(value):
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0:
        raise argparse.ArgumentTypeError('expected a finite, nonnegative number of seconds')
    return seconds


def parser():
    p = argparse.ArgumentParser(prog='survival')
    sub = p.add_subparsers(dest='command', required=True)
    init = sub.add_parser('init', help='Create a commented experiment configuration')
    init.add_argument('exp_dir', type=Path)
    init.add_argument('--language', default='java', choices=['java', 'javascript'])
    init.add_argument('--build', default=None, choices=['maven', 'npm', 'pnpm', 'yarn', 'auto'])
    execute = sub.add_parser('run', help='Run or resume experiment stages')
    execute.add_argument('exp_dir', type=Path)
    selection = execute.add_mutually_exclusive_group()
    selection.add_argument('--until', choices=STAGES)
    selection.add_argument('--stage', choices=STAGES)
    resend_help = 'Archive and re-send interrupted native model requests (may incur duplicate charges)'
    execute.add_argument('--resend-interrupted', action='store_true', help=resend_help)
    execute.add_argument('--force', action='store_true')
    execute.add_argument('--keep-work', action='store_true', help='Retain successful checkouts and stage scratch')
    execute.add_argument('--background', action='store_true')
    execute.add_argument('--no-panel', action='store_true', help='Disable the terminal progress panel')
    progress_help = 'Omit progress suffixes from run logs'
    execute.add_argument('--no-progress', action='store_true', help=progress_help)
    execute.add_argument('--group')
    execute.add_argument('--lock-fd', type=int, help=argparse.SUPPRESS)
    execute.add_argument('--ready-fd', type=int, help=argparse.SUPPRESS)
    pack = sub.add_parser('archive', help='Verify an experiment archive, optionally pruning local files')
    pack.add_argument('exp_dir', type=Path)
    pack.add_argument('--dest', type=Path, help='Destination root (defaults to archive.destination)')
    pack.add_argument('--include-work', action='store_true')
    pack.add_argument('--prune', action='store_true')
    pack.add_argument('--yes', action='store_true', help='Skip the prune confirmation')
    pack.add_argument('--new-zip', action='store_true',
                      help='With --prune, write a new ZIP even if an identical indexed archive exists')
    pack.add_argument('--dry-run', action='store_true', help='Show file counts and sizes without writing')
    for name in ('show', 'status', 'stop', 'rehash'):
        command = sub.add_parser(name)
        command.add_argument('exp_dir', type=Path)
        if name == 'stop':
            wait = command.add_mutually_exclusive_group()
            wait.add_argument('--wait', type=wait_seconds, default=300, metavar='SECONDS',
                              help='Wait for in-flight native model calls (default: 300 seconds)')
            wait.add_argument('--no-wait', dest='wait', action='store_const', const=0,
                              help='Stop immediately, interrupting in-flight requests')
        if name == 'show':
            command.add_argument('stage', choices=STAGES)
        if name == 'status':
            command.add_argument('--watch', action='store_true', help='Refresh progress every five seconds until the run stops')
            command.add_argument('--no-panel', action='store_true', help='Use plain status output')
    imp = sub.add_parser('import')
    imp.add_argument('exp_dir', type=Path)
    imp.add_argument('--from', dest='source', type=Path, required=True)
    imp.add_argument('--what', required=True)
    policy = sub.add_parser('policy', help='Plan and run checkpoint policies over a completed baseline')
    policy_sub = policy.add_subparsers(dest='policy_command', required=True)
    for name in ('plan', 'run', 'status'):
        command = policy_sub.add_parser(name)
        command.add_argument('exp_dir', type=Path)
        if name == 'status':
            command.add_argument('--watch', action='store_true', help='Refresh policy progress every five seconds until the run stops')
        if name == 'run':
            command.add_argument('--no-progress', action='store_true', help=progress_help+' and suppress policy heartbeats')
            command.add_argument('--resend-interrupted', action='store_true', help=resend_help)
            command.add_argument('--background', action='store_true')
            command.add_argument('--lock-fd', type=int, help=argparse.SUPPRESS)
            command.add_argument('--ready-fd', type=int, help=argparse.SUPPRESS)
            command.add_argument('--until', choices=('pools', 'survive', 'cover', 'report'), default='report')
            command.add_argument('--force', action='store_true')
            command.add_argument('--keep-work', action='store_true', help='Retain successful checkouts and stage scratch')
    dashboard = sub.add_parser('dashboard')
    build = dashboard.add_subparsers(dest='dashboard_command', required=True).add_parser('build')
    build.add_argument('--experiments', type=Path, required=True)
    build.add_argument('--out', type=Path, required=True)
    return p


def show_status(args, display):
    exp = args.exp_dir
    if message := archived_status(exp):
        print(message)
        return
    verify_existing_tree(exp/'dev/src-test-t', record=False)
    if not (exp/'experiment.yaml').exists():
        from .summary import saved_status
        saved = saved_status(exp)
        if saved is None:
            raise FileNotFoundError(exp/'experiment.yaml')
        print(saved)
        return
    config = load(exp)
    if args.watch:
        from .panel import watch
        watch(exp, config, no_panel=args.no_panel, display=display)
    else:
        print(status(exp, config, display=display))


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        # The background child writes stdout into state/background.log, a UTC record.
        display = (UTC_DISPLAY if args.command in ('run', 'policy') and getattr(args, 'lock_fd', None) is not None
                   else load_display_settings())
        if args.command == 'init':
            build = args.build or ('maven' if args.language == 'java' else 'auto')
            if (args.language == 'java') != (build == 'maven'):
                raise ConfigError('project.language/project.build: implemented: java/maven, and javascript with npm, pnpm, yarn or auto')
            path = args.exp_dir / 'experiment.yaml'
            args.exp_dir.mkdir(parents=True, exist_ok=True)
            name = 'experiment-template.yaml' if args.language == 'java' else 'experiment-template-javascript.yaml'
            text = files('test_survival').joinpath(name).read_text()
            if args.language == 'javascript':
                text = text.replace('  build: auto ', f'  build: {build} '.ljust(len('  build: auto ')), 1)
            with path.open('x') as stream:
                stream.write(text)
            print(path)
        elif args.command == 'archive':
            archive(args.exp_dir, destination=args.dest or display.archive_destination,
                    include_work=args.include_work, prune=args.prune, yes=args.yes, dry_run=args.dry_run,
                    new_zip=args.new_zip)
        elif args.command == 'status':
            show_status(args, display)
        elif args.command == 'policy':
            from .policy.pipeline import command
            command(args, display=display)
        elif args.command == 'dashboard':
            from .dashboard.build import build
            build(args.experiments, args.out)
        elif args.command == 'import':
            from .importer import import_experiment
            import_experiment(args.exp_dir, args.source, args.what, display=display)
        elif args.command == 'stop':
            stop(args.exp_dir, wait=args.wait, display=display)
        elif args.command == 'show' and (args.exp_dir/'results').is_dir():
            from .summary import show
            print(show(args.exp_dir, args.stage))
        else:
            config = load(args.exp_dir)
            if args.command == 'rehash':
                from .pipeline import rehash
                print(f'Rehashed {rehash(args.exp_dir, config)} completed stages')
            elif args.command == 'show':
                from .summary import show
                print(show(args.exp_dir, args.stage))
            else:
                options = {key: getattr(args, key) for key in ('until', 'stage', 'force', 'group', 'keep_work', 'resend_interrupted', 'no_progress')}
                if args.background:
                    pid, log_path = background(args.exp_dir, **options)
                    print(f'PID {pid}; log {log_path}')
                elif args.lock_fd is not None:
                    if args.ready_fd is not None:
                        ready = os.read(args.ready_fd, 1)
                        os.close(args.ready_fd)
                        if ready != b'1':
                            raise PipelineError('Background startup was interrupted')
                    with run_lock(args.exp_dir, args.lock_fd):
                        run(args.exp_dir, config, locked=True, no_panel=args.no_panel, display=display, **options)
                else:
                    run(args.exp_dir, config, no_panel=args.no_panel, display=display, **options)
        return 0
    except (ConfigError, DisplayConfigError, PipelineError, InterruptedModelCall, ArchiveError, FrozenTreeMismatch, FileExistsError, FileNotFoundError) as exc:
        print(f'survival: {exc}', file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('survival: interrupted; saved stage state can be resumed', file=sys.stderr)
        return 130
    except Exception as exc:
        print(f'survival: {type(exc).__name__}; see stage evidence', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
