"""Checkouts, installs, builds and test runs of a JavaScript project.

Every commit is extracted with `git archive`, its dependencies are installed
from its own lockfile, and its build script produces the files its package
entry points to. Tests import the package by its name, so each commit's tests
load that commit's published entry. Tests run under the harness in `runtime/`,
which records each test's verdict and the production lines it executed: Mocha
files in one Node.js process per group, node-tap files in one process per file.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time

from ..io import atomic_text, now, read_json, write_json

RUNTIME = Path(__file__).with_name('runtime')
RUNTIME_FILES = ('package.json', 'package-lock.json', 'statements.js', 'coverage.js', 'harness.js', 'universe.js', 'exports.js')
LOCKFILES = (('pnpm-lock.yaml', 'pnpm'), ('yarn.lock', 'yarn'), ('package-lock.json', 'npm'), ('npm-shrinkwrap.json', 'npm'))
INSTALL_INPUTS = ('package.json', 'pnpm-lock.yaml', 'yarn.lock', 'package-lock.json', 'npm-shrinkwrap.json',
                  '.npmrc', '.yarnrc', '.yarnrc.yml', 'pnpm-workspace.yaml', '.pnpmfile.cjs')
GENERATED_DIR = '.survival-generated'
# A test run is stopped when no test has started for the test_class limit plus
# this many seconds.
STALL_GRACE = 30


class JavaScriptError(RuntimeError):
    pass


def settings(config):
    return config['javascript']


def tail(path, limit=4000):
    try:
        return Path(path).read_text(errors='replace')[-limit:]
    except OSError:
        return ''


def relocatable(modules, checkout):
    """True when moving `modules` keeps every symbolic link in it working.

    A relative link must stay inside `modules` (pnpm's virtual store, `.bin`);
    one that leaves it (a `file:`, workspace or sibling package) would point
    elsewhere after the move. An absolute link must not point into the
    checkout, which is removed when the commit is released.
    """
    modules, checkout = Path(os.path.abspath(modules)), Path(os.path.abspath(checkout))
    for folder, directories, names in os.walk(modules):
        for name in directories+names:
            entry = Path(folder)/name
            if not entry.is_symlink():
                continue
            target = os.readlink(entry)
            resolved = Path(os.path.normpath(entry.parent/target))
            if os.path.isabs(target):
                if resolved == checkout or checkout in resolved.parents:
                    return False
            elif not (resolved == modules or modules in resolved.parents):
                return False
    return True


class JavaScriptAdapter:
    def __init__(self, exp, config):
        self.exp = Path(exp).resolve()
        self.config = config
        self.js = settings(config)
        self.repo = Path(config['project']['repo'])
        self.work = self.exp/'work/js'
        module = config['project']['module'].removeprefix('./').strip('/')
        self.module = '' if module in ('', '.') else module

    # Git ---------------------------------------------------------------
    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], text=True).strip()

    def show(self, sha, path):
        result = subprocess.run(['git', '-C', str(self.repo), 'show', f'{sha}:{path}'], capture_output=True)
        return result.stdout.decode(errors='replace') if result.returncode == 0 else None

    def package_path(self, path):
        return f'{self.module}/{path}' if self.module else path

    # Checkouts -----------------------------------------------------------
    def checkout_dir(self, index):
        return self.work/'checkouts'/str(index)

    def root(self, index):
        """The package root of a commit's checkout."""
        folder = self.checkout_dir(index)
        return folder/self.module if self.module else folder

    def checkout(self, index, sha):
        target = self.checkout_dir(index)
        marker = self.work/'checkout-records'/f'{index}.json'
        if read_json(marker, {}).get('sha') == sha and target.is_dir():
            return self.root(index)
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
        archive = subprocess.Popen(['git', '-C', str(self.repo), 'archive', '--format=tar', sha], stdout=subprocess.PIPE)
        subprocess.run(['tar', '-x', '-C', str(target)], stdin=archive.stdout, check=True)
        archive.stdout.close()
        if archive.wait() != 0:
            raise JavaScriptError(f'git archive failed for {sha}')
        write_json(marker, dict(index=index, sha=sha, created=now()))
        return self.root(index)

    # Dependencies and build ------------------------------------------------
    def package_manager(self, root):
        chosen = self.config['project']['build']
        if chosen in ('npm', 'pnpm', 'yarn'):
            return chosen
        for name, manager in LOCKFILES:
            if (root/name).is_file():
                return manager
        return 'npm'

    def install_key(self, root, manager):
        digest = hashlib.sha256(manager.encode())
        for name in INSTALL_INPUTS:
            path = root/name
            if path.is_file():
                digest.update(name.encode()+b'\0'+path.read_bytes()+b'\0')
        digest.update(json.dumps(dict(self.js['install']), sort_keys=True).encode())
        return digest.hexdigest()[:20]

    def install_command(self, root, manager):
        ignore = self.js['install']['ignore_scripts']
        if manager == 'pnpm':
            command = ['pnpm', 'install', '--frozen-lockfile', '--config.confirmModulesPurge=false']
            if ignore:
                command.append('--ignore-scripts')
        elif manager == 'yarn':
            command = ['yarn', 'install', '--frozen-lockfile', '--non-interactive', '--network-timeout', '600000']
            if ignore:
                command.append('--ignore-scripts')
        else:
            command = ['npm', 'ci' if (root/'package-lock.json').is_file() or (root/'npm-shrinkwrap.json').is_file() else 'install',
                       '--no-audit', '--no-fund']
            if ignore:
                command.append('--ignore-scripts')
        return command

    def environment(self, extra=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith(('NODE_OPTIONS', 'npm_config_', 'TAP_'))}
        env.update(CI='true', COREPACK_ENABLE_DOWNLOAD_PROMPT='0', COREPACK_ENABLE_STRICT='0', NO_UPDATE_NOTIFIER='1')
        if extra:
            env.update(extra)
        return env

    def execute(self, command, cwd, log, timeout, env=None, stall=None, stop=None):
        """Run a command. stall is (file, seconds): the command is also stopped,
        with exit code 'stalled', when the file has not grown for that long.
        stop is a threading.Event: once it is set the command is stopped, with
        exit code 'stopped'. Such a command runs in a process group of its own,
        and however it is stopped (the event, the timeout, an interrupt) every
        process of the group is stopped with it: what it started must not go on
        working in folders the caller then cleans or uses again."""
        log = Path(log)
        log.parent.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        with log.open('w') as stream:
            stream.write('$ '+' '.join(command)+'\n')
            stream.flush()
            try:
                process = subprocess.Popen(command, cwd=cwd, stdout=stream, stderr=subprocess.STDOUT,
                                           env=env or self.environment(), stdin=subprocess.DEVNULL,
                                           **(dict(process_group=0) if stop is not None else {}))
            except FileNotFoundError as exc:
                stream.write(f'\n{exc}\n')
                code = 'missing-tool'
            else:
                try:
                    code = self._wait(process, started+timeout, stall, stop)
                except BaseException:
                    # An interrupted wait must not leave the command running.
                    self._end(process, stop is not None)
                    raise
        return dict(command=command, exit_code=code, seconds=round(time.monotonic()-started, 3),
                    log=str(log.relative_to(self.exp)))

    @staticmethod
    def _wait(process, deadline, stall, stop=None):
        watched, quiet = stall or (None, None)
        size, moved = -1, time.monotonic()
        while True:
            current = time.monotonic()
            if watched is not None:
                try:
                    grown = watched.stat().st_size
                except OSError:
                    grown = -1
                if grown != size:
                    size, moved = grown, current
            if stop is not None and stop.is_set():
                code = 'stopped'
            elif current >= deadline:
                code = 'timeout'
            elif watched is not None and current-moved >= quiet:
                code = 'stalled'
            else:
                try:
                    return process.wait(1 if watched is not None or stop is not None else deadline-current)
                except subprocess.TimeoutExpired:
                    continue
            JavaScriptAdapter._end(process, stop is not None)
            return code

    @staticmethod
    def _end(process, group):
        """Kill the command; with group, every process of the group it leads."""
        if group:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.kill()
        process.wait()

    @contextmanager
    def install_lock(self):
        path = self.work/'install.lock'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def install(self, index, root):
        """Install from the commit's lockfile, reusing an identical earlier install."""
        manager = self.package_manager(root)
        key = self.install_key(root, manager)
        store = self.work/'node-modules'/key
        logs = self.exp/'results/js-logs'
        link = root/'node_modules'
        with self.install_lock():
            if (store/'complete.json').is_file():
                result = dict(read_json(store/'complete.json'), cached=True)
            else:
                if store.exists():
                    shutil.rmtree(store)
                if link.is_symlink() or link.exists():
                    link.unlink() if link.is_symlink() else shutil.rmtree(link)
                result = self.execute(self.install_command(root, manager), root, logs/f'{index}-install.log',
                                      self.config['runner']['timeouts']['build'])
                result.update(manager=manager, key=key, cached=False)
                if result['exit_code'] != 0:
                    return result
                if (root/'node_modules').is_dir() and not relocatable(root/'node_modules', self.checkout_dir(index)):
                    # Links out of node_modules (file:, workspace or sibling packages) break once
                    # node_modules moves: keep this install in the checkout, unshared.
                    result.update(shared=False)
                    return result
                store.mkdir(parents=True)
                if (root/'node_modules').is_dir():
                    shutil.move(str(root/'node_modules'), str(store/'node_modules'))
                else:
                    (store/'node_modules').mkdir()
                write_json(store/'complete.json', {k: v for k, v in result.items() if k != 'cached'})
        if link.is_symlink() or link.exists():
            link.unlink() if link.is_symlink() else shutil.rmtree(link)
        link.symlink_to(store/'node_modules', target_is_directory=True)
        return result

    def build(self, index, sha):
        root = self.checkout(index, sha)
        record = dict(index=index, sha=sha, started=now(), node=self.node_version())
        install = self.install(index, root)
        record['install'] = install
        if install['exit_code'] != 0:
            record.update(build='fail', reason='install failed', excerpt=tail(self.exp/install['log']))
        else:
            script = self.js['build_script']
            scripts = (json.loads((root/'package.json').read_text()).get('scripts') or {}) if (root/'package.json').is_file() else {}
            if script and script in scripts:
                result = self.execute(['npm', 'run', script, '--silent'], root, self.exp/f'results/js-logs/{index}-build.log',
                                      self.config['runner']['timeouts']['build'])
                record['build_script'] = result
                ok = result['exit_code'] == 0
                record.update(build='ok' if ok else 'fail')
                if not ok:
                    record.update(reason='build script failed', excerpt=tail(self.exp/result['log']))
            else:
                record.update(build='ok', build_script=None)
        record['finished'] = now()
        write_json(self.exp/f'results/builds/{index}.json', record)
        return record

    def node_version(self):
        try:
            return subprocess.check_output(['node', '--version'], text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            return None

    # Runtime -------------------------------------------------------------
    def runtime(self):
        """Install the harness and its pinned dependencies once per experiment."""
        target = self.work/'runtime'
        digest = hashlib.sha256(b''.join((RUNTIME/name).read_bytes() for name in RUNTIME_FILES)).hexdigest()
        marker = target/'installed.json'
        if read_json(marker, {}).get('sha256') == digest:
            return target
        with self.install_lock():
            if read_json(marker, {}).get('sha256') == digest:
                return target
            if target.exists():
                shutil.rmtree(target)
            target.mkdir(parents=True)
            for name in RUNTIME_FILES:
                shutil.copy2(RUNTIME/name, target/name)
            result = self.execute(['npm', 'ci', '--no-audit', '--no-fund', '--ignore-scripts'], target,
                                  self.exp/'results/js-logs/runtime-install.log', self.config['runner']['timeouts']['build'])
            if result['exit_code'] != 0:
                raise JavaScriptError('Installing the JavaScript runtime failed; see '+result['log'])
            write_json(marker, dict(sha256=digest, installed=now()))
        return target

    def node(self, script, *args, timeout=None, cwd=None):
        runtime = self.runtime()
        result = subprocess.run(['node', str(runtime/script), *map(str, args)], capture_output=True, text=True,
                                timeout=timeout or self.config['runner']['timeouts']['build'], cwd=cwd, env=self.environment())
        if result.returncode != 0:
            raise JavaScriptError(f'{script} failed: {result.stderr[-2000:]}')
        return json.loads(result.stdout)

    # Source files --------------------------------------------------------
    def production_files(self, root):
        """Production source files: under the configured source folders, not tests or declarations."""
        files = []
        extensions = tuple(self.js['extensions'])
        for folder in self.js['sources']:
            base = root/folder
            if not base.is_dir():
                continue
            for path in sorted(base.rglob('*')):
                relative = path.relative_to(root).as_posix()
                if (path.is_file() and relative.endswith(extensions) and not relative.endswith('.d.ts')
                        and 'node_modules' not in path.relative_to(root).parts):
                    files.append(relative)
        return files

    def universe(self, index, files):
        if not files:
            return dict(files={}, errors={})
        return self.node('universe.js', self.root(index), *files)

    # Test placement ------------------------------------------------------
    def package_name(self, root):
        return json.loads((root/'package.json').read_text())['name']

    def link_modules(self, folder, root, sources):
        """A test folder's own node_modules: the package itself and frozen test dependencies."""
        modules = folder/'node_modules'
        if modules.is_symlink():
            modules.unlink()
        elif modules.exists():
            shutil.rmtree(modules)
        modules.mkdir(parents=True)
        name = self.package_name(root)
        for source in sources:
            if not source.is_dir():
                continue
            for entry in sorted(source.iterdir()):
                if entry.name.startswith('.'):
                    continue
                if entry.name.startswith('@') and entry.is_dir():
                    for scoped in sorted(entry.iterdir()):
                        full = f'{entry.name}/{scoped.name}'
                        if full != name and not (modules/full).exists():
                            (modules/entry.name).mkdir(exist_ok=True)
                            (modules/full).symlink_to(scoped.resolve(), target_is_directory=True)
                elif entry.name != name and not (modules/entry.name).exists():
                    (modules/entry.name).symlink_to(entry.resolve(), target_is_directory=entry.is_dir())
        target = modules/name
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink() or target.exists():
            target.unlink()
        target.symlink_to(root.resolve(), target_is_directory=True)

    def frozen_tests_digest(self):
        """Digest of the frozen developer test tree as it is on disk, helpers included."""
        frozen = self.exp/'dev/js-tests-t'
        digest = hashlib.sha256()
        for path in sorted(p for p in frozen.rglob('*') if p.is_file() or p.is_symlink()):
            data = os.readlink(path).encode() if path.is_symlink() else path.read_bytes()
            digest.update(path.relative_to(frozen).as_posix().encode()+b'\0'+data+b'\0')
        digest.update(read_json(self.exp/'dev/js-tests-t.json', {}).get('module_type', 'commonjs').encode())
        return digest.hexdigest()

    def place_dev_tests(self, index):
        """Replace the commit's test folder with the frozen developer tests of t."""
        root = self.root(index)
        frozen = self.exp/'dev/js-tests-t'
        digest = self.frozen_tests_digest()
        target = root/self.js['test_dir']
        marker = root/'.survival-dev-tests.json'
        if read_json(marker, {}).get('sha256') == digest and target.is_dir():
            return target
        if target.is_symlink():
            target.unlink()
        elif target.exists():
            shutil.rmtree(target)
        shutil.copytree(frozen, target, symlinks=True)
        if not (target/'package.json').exists():
            kind = read_json(self.exp/'dev/js-tests-t.json').get('module_type', 'commonjs')
            write_json(target/'package.json', dict(type=kind))
        self.link_modules(target, root, [self.root(0)/'node_modules'])
        write_json(marker, dict(sha256=digest))
        return target

    def place_generated(self, index, group, files):
        """Copy a group's generated test files into the checkout; return their placed paths."""
        root = self.root(index)
        target = root/GENERATED_DIR/group
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
        write_json(target/'package.json', dict(type='commonjs'))
        self.link_modules(target, root, [self.runtime()/'node_modules'])
        placed = {}
        for relative, source in files.items():
            path = target/relative
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, path)
            placed[relative] = path
        return target, placed

    # Test runs -----------------------------------------------------------
    def run_tests(self, index, label, runner, base, files, production, *, coverage=True, ui='bdd', alone=False):
        """Run Mocha test files in one process; on a crash or timeout, run each file alone.

        With alone, every file runs in a process of its own from the start, as
        generated files do: they are written one at a time, and in a shared
        process a file that replaces a module the others load fails their tests.

        node-tap files always run alone, one process per file, as the node-tap
        command runs them: a file is one root test there, so in a shared
        process a plan or an early end of one file's root test ends the tests
        of the files after it without an error.

        A run that stops moving (a test in an endless loop) is stopped without
        waiting for the limit of the whole run, and counts as timed out.

        ui is the Mocha interface the files are written for (bdd, tdd, exports).

        Returns {'units': {id: row}, 'load_errors': {file: message},
        'timeouts': [file], 'crashes': {file: excerpt}}.
        """
        runs = self.work/'runs'/label
        if runs.exists():
            shutil.rmtree(runs)
        runs.mkdir(parents=True)
        result = dict(units={}, load_errors={}, timeouts=[], crashes={})
        if not files:
            return result
        batch = None
        if runner != 'tap' and not alone:
            batch = self._harness(index, runs/'all', runner, base, files, production, coverage, ui)
            if batch['done']:
                self._merge(result, batch)
                return result
        # A test that hangs or kills the process hides the rest of the batch.
        for number, file in enumerate(files):
            # A run of one file was that file alone already.
            single = batch if batch is not None and len(files) == 1 else self._harness(
                index, runs/f'file-{number}', runner, base, [file], production, coverage, ui)
            self._merge(result, single)
            relative = Path(file).relative_to(base).as_posix()
            if not single['done']:
                if single['exit'] in ('timeout', 'stalled'):
                    result['timeouts'].append(relative)
                else:
                    result['crashes'][relative] = single['excerpt']
        return result

    @staticmethod
    def _merge(result, run):
        for row in run['units']:
            result['units'].setdefault(row['id'], row)
        result['load_errors'].update(run['load_errors'])

    def _harness(self, index, folder, runner, base, files, production, coverage, ui='bdd'):
        folder.mkdir(parents=True, exist_ok=True)
        root = self.root(index)
        runtime = self.runtime()
        spec = dict(root=str(root.resolve()), production=production, runner=runner, base=str(base),
                    files=[str(f) for f in files], out=str(folder/'events.jsonl'),
                    timeout_ms=self.config['runner']['timeouts']['test_class']*1000, coverage=coverage,
                    mocha=str(runtime/'node_modules/mocha'), ui=ui)
        write_json(folder/'spec.json', spec)
        Path(spec['out']).unlink(missing_ok=True)
        timeout = self.config['runner']['timeouts']['test_class']*max(len(files), 1)+60
        timeout = min(timeout, self.config['runner']['timeouts']['build']*4)
        # The harness writes a record whenever a file starts to load and a test
        # or hook starts, so a run that writes nothing for longer than one test
        # may take is stuck in a test that will not end.
        quiet = self.config['runner']['timeouts']['test_class']+STALL_GRACE
        run = self.execute(['node', str(runtime/'harness.js'), str(folder/'spec.json')], root, folder/'output.log', timeout,
                           env=self.environment({'TAP_TIMEOUT': '0', 'TAP_BUFFER': '0', 'TAP_JOBS': '1', 'NO_COLOR': '1'}),
                           stall=(Path(spec['out']), quiet))
        events = []
        if Path(spec['out']).is_file():
            for line in Path(spec['out']).read_text().splitlines():
                try:
                    events.append(json.loads(line))
                except ValueError:
                    pass
        return dict(units=[e for e in events if e.get('event') == 'unit'],
                    load_errors={e['file']: e['message'] for e in events if e.get('event') == 'load-error'},
                    done=any(e.get('event') == 'done' for e in events), exit=run['exit_code'],
                    excerpt=tail(folder/'output.log', 2000))

    def release(self, index):
        """Remove a checkout; its node_modules is a link into the shared install store."""
        target = self.checkout_dir(index)
        if target.exists():
            shutil.rmtree(target)
        (self.work/'checkout-records'/f'{index}.json').unlink(missing_ok=True)
