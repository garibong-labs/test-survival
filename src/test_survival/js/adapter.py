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
from pathlib import Path, PurePosixPath
import shutil
import signal
import stat as stat_module
import subprocess
import threading
import time

from ..config import CHECKOUT_RULE  # noqa: F401  (the rule this module implements; see restore_tree)
from ..io import atomic_text, now, read_json, write_json

RUNTIME = Path(__file__).with_name('runtime')
RUNTIME_FILES = ('package.json', 'package-lock.json', 'statements.js', 'coverage.js', 'harness.js', 'universe.js', 'exports.js')
LOCKFILES = (('pnpm-lock.yaml', 'pnpm'), ('yarn.lock', 'yarn'), ('package-lock.json', 'npm'), ('npm-shrinkwrap.json', 'npm'))
INSTALL_INPUTS = ('package.json', 'pnpm-lock.yaml', 'yarn.lock', 'package-lock.json', 'npm-shrinkwrap.json',
                  '.npmrc', '.yarnrc', '.yarnrc.yml', 'pnpm-workspace.yaml', '.pnpmfile.cjs')
GENERATED_DIR = '.survival-generated'
# A test run is stopped when no test has started for the test limit plus this
# many seconds.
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
        self._trees = {}
        self._tree_locks = {}
        self._tree_guard = threading.Lock()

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

    def checkout(self, index, sha, fresh=False):
        """Extract a commit; one that is extracted already is kept unless `fresh`."""
        target = self.checkout_dir(index)
        marker = self.work/'checkout-records'/f'{index}.json'
        if not fresh and read_json(marker, {}).get('sha') == sha and target.is_dir():
            return self.root(index)
        if target.exists():
            shutil.rmtree(target)
        self.forget_tree(index)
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
            done = read_json(store/'complete.json')
            # An install that does not say what it installed was made before runs were cleaned
            # up after: a test may have installed into it since. It is installed again.
            if done is not None and 'installed' in done:
                result = dict({k: v for k, v in done.items() if k != 'installed'}, cached=True)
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
                # Said before any checkout links to it: every checkout that shares the install
                # knows the same packages, whatever a test at another commit installs meanwhile.
                write_json(store/'complete.json', {**{k: v for k, v in result.items() if k != 'cached'},
                                                   'installed': self._installed(store/'node_modules')})
        if link.is_symlink() or link.exists():
            link.unlink() if link.is_symlink() else shutil.rmtree(link)
        link.symlink_to(store/'node_modules', target_is_directory=True)
        return result

    def build(self, index, sha, again=False):
        """Extract, install and build a commit; record the build and the tree it left.

        With again, a checkout that prepare built is built once more because its
        tree is not on record (`recorded`): a failure then is written beside the
        logs and the record of the first build stays, so the commit is not taken
        for one that never built.
        """
        # A checkout that is built again starts from the tree its last build left. One without
        # that record (its build failed, or a version before trees were recorded built it and
        # ran tests in it since) is extracted again: what is in it cannot be told from damage.
        root = self.checkout(index, sha, fresh=self._tree(index) is None)
        if self._tree(index) is not None:
            self._restore(index)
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
        if record['build'] == 'ok':
            self.snapshot_tree(index)
        attempt = self.exp/f'results/js-logs/{index}-rebuild.json'
        if again and record['build'] != 'ok':
            write_json(attempt, record)
        else:
            write_json(self.exp/f'results/builds/{index}.json', record)
            attempt.unlink(missing_ok=True)
        return record

    # The tree of a checkout ------------------------------------------------
    def _tree_record(self, index):
        return self.work/'checkout-records'/f'{index}-tree.json'

    def _tree_kept(self, index):
        return self.work/'checkout-records'/f'{index}-kept'

    def _tree_lock(self, index):
        with self._tree_guard:
            return self._tree_locks.setdefault(index, threading.Lock())

    def _tree(self, index):
        """The record of the tree a checkout's build left, or None where this rule has none."""
        record = self._trees.get(index)
        if record is None:
            record = read_json(self._tree_record(index))
            if record is None or record.get('rule') != CHECKOUT_RULE:
                return None
            self._trees[index] = record
        return record

    def recorded(self, index):
        """Make sure the tree a checkout's build left is on record; return the record.

        A checkout without one was built by a version that did not record trees,
        and tests may have run in it since: nothing tells what its build left
        from what a test left. It is extracted and built again, not taken as it
        is. Tests are placed after this, never before: a new extraction holds
        no placed test.
        """
        with self._tree_lock(index):
            return self._recorded(index)

    def _recorded(self, index):
        record = self._tree(index)
        if record is not None:
            return record
        from ..pipeline import log
        sha = read_json(self.work/'checkout-records'/f'{index}.json', {}).get('sha')
        if sha:
            log(self.exp, f'checkout {index}: the tree its build left is not on record; it is extracted and built again', self.config)
        else:
            # work/ holds no result and can be removed once an experiment is measured. A commit
            # prepare built is still on record: a stage that needs its checkout builds it again.
            built = read_json(self.exp/f'results/builds/{index}.json', {})
            sha = built.get('sha') if built.get('build') == 'ok' else None
            if not sha:
                raise JavaScriptError(f'Checkout {index} is not extracted; run prepare first')
            log(self.exp, f'checkout {index}: it is no longer under work/; it is extracted and built again', self.config)
        build = self.build(index, sha, again=True)
        if build['build'] != 'ok':
            # The build record of prepare stays as it is: a commit that built then is still one
            # of the commits this run measures, and the run stops here, so the next run builds
            # it again and no report is written without it.
            raise JavaScriptError(f'Checkout {index} has no record of the tree its build left, and building it again failed '
                                  f'({build.get("reason")}); see results/js-logs/{index}-rebuild.json. The record of its first '
                                  'build is kept and the next run builds it again; if it no longer builds, run prepare with '
                                  '--force to record that')
        return self._tree(index)

    def forget_tree(self, index):
        """Drop the recorded tree of a checkout that is removed or extracted again."""
        self._trees.pop(index, None)
        self._tree_record(index).unlink(missing_ok=True)
        if self._tree_kept(index).exists():
            shutil.rmtree(self._tree_kept(index))

    def _tree_walk(self, index):
        """The files and folders of a checkout that a test run must leave alone.

        Returns ({relative path: lstat}, [relative folder], {dependency folder:
        [what is installed in it]}). Left out are the generated test files placed
        for a run and the developer test folder with its marker, which
        `place_dev_tests` replaces by the tests of t. A dependency folder (any
        `node_modules`, also the link to an install that checkouts share) is not
        walked: what is installed in it is listed by name.
        """
        top, outside = str(self.checkout_dir(index)), self._outside(index)
        files, folders, dependencies = {}, [], {}
        for here, directories, names in os.walk(top):
            descend = []
            for name in sorted(directories):
                path = os.path.join(here, name)
                if path in outside:
                    continue
                if name == 'node_modules':
                    dependencies[os.path.relpath(path, top)] = self._installed(path)
                    if os.path.islink(path):
                        names.append(name)
                elif os.path.islink(path):
                    names.append(name)
                else:
                    descend.append(name)
                    folders.append(os.path.relpath(path, top))
            directories[:] = descend
            for name in names:
                path = os.path.join(here, name)
                if path not in outside:
                    files[os.path.relpath(path, top)] = os.lstat(path)
        return files, folders, dependencies

    def _outside(self, index):
        """The paths of a checkout that placing tests writes, which a run is not held to."""
        root = self.root(index)
        return {str(root/GENERATED_DIR), str(root/self.js['test_dir']), str(root/'.survival-dev-tests.json')}

    @staticmethod
    def _said(folder):
        """What the install behind a dependency folder says it installed; None for a folder of the checkout's own.

        Checkouts with the same lockfile share one install, and a test at one of
        them can install into it while another is built: what the install wrote
        down before any checkout was linked to it is the same for all of them.
        """
        if os.path.islink(folder):
            return read_json(Path(os.readlink(folder)).parent/'complete.json', {}).get('installed')
        return None

    @staticmethod
    def _installed(folder):
        """What is installed in a dependency folder: `name`, `@scope/name` and `.bin/command`.

        Other entries that begin with a dot (npm's own record, the caches tools
        keep there) are not installed packages.
        """
        found = []
        try:
            for name in os.listdir(folder):
                path = os.path.join(folder, name)
                if (name.startswith('@') or name == '.bin') and os.path.isdir(path) and not os.path.islink(path):
                    found.extend(f'{name}/{inner}' for inner in os.listdir(path))
                elif not name.startswith('.'):
                    found.append(name)
        except FileNotFoundError:
            # A link whose install is gone, or a folder another run is removing.
            pass
        return sorted(found)

    @staticmethod
    def _blob(path):
        """The id git gives a file's content (SHA-1 object format)."""
        digest = hashlib.sha1(b'blob %d\0' % os.path.getsize(path))
        with open(path, 'rb') as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b''):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _signature(stat):
        return [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat_module.S_IMODE(stat.st_mode)]

    def _tracked(self, sha):
        """{path: blob id} of the regular files of a commit."""
        listing = subprocess.run(['git', '-C', str(self.repo), 'ls-tree', '-r', '-z', sha], capture_output=True)
        tracked = {}
        if listing.returncode == 0:
            for entry in listing.stdout.split(b'\0'):
                head, _, path = entry.partition(b'\t')
                fields = head.split()
                if len(fields) == 3 and fields[1] == b'blob' and fields[0] in (b'100644', b'100755'):
                    tracked[os.fsdecode(path)] = fields[2].decode()
        return tracked

    def snapshot_tree(self, index):
        """Record the tree of a checkout as its build left it.

        The record names every file with the id of its content. A file whose
        content is not the commit's (a build output, a file the install wrote)
        is also copied beside the record, so every file can be put back: from
        the repository or from that copy.
        """
        top = self.checkout_dir(index)
        sha = read_json(self.work/'checkout-records'/f'{index}.json', {}).get('sha')
        tracked = self._tracked(sha) if sha else {}
        kept = self._tree_kept(index)
        if kept.exists():
            shutil.rmtree(kept)
        files, folders, dependencies = self._tree_walk(index)
        for folder, listed in dependencies.items():
            said = self._said(top/folder)
            dependencies[folder] = listed if said is None else said
        entries = {}
        for relative, stat in files.items():
            path = top/relative
            if stat_module.S_ISLNK(stat.st_mode):
                entries[relative] = dict(link=os.readlink(path))
            elif stat_module.S_ISREG(stat.st_mode):
                blob = self._blob(path)
                from_git = tracked.get(relative) == blob
                if not from_git:
                    (kept/relative).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, kept/relative)
                entries[relative] = dict(blob=blob, git=from_git, stat=self._signature(stat))
            else:
                # A socket or a pipe: known, never put back.
                entries[relative] = dict(other=True)
        record = dict(index=index, sha=sha, rule=CHECKOUT_RULE, created=now(), folders=folders,
                      dependencies=dependencies, files=entries)
        write_json(self._tree_record(index), record)
        self._trees[index] = record
        return record

    def restore_tree(self, index):
        """Put a checkout back as its build left it; return the paths a run had changed.

        A test is free to write: one that replaces, removes or adds a file of
        the package (a rule file written into the folder the package loads its
        rules from and removed again, taking the package's own file with it)
        would change the package for every test that runs at the commit after
        it. Files are compared by size, times and mode, and by content when
        those differ. A checkout whose build left no record is extracted and
        built again first (`recorded`).
        """
        with self._tree_lock(index):
            self._recorded(index)
            return self._restore(index)

    def _restore(self, index):
        """restore_tree for a checkout whose record is at hand; the caller holds what keeps other runs out."""
        record = self._tree(index)
        top = self.checkout_dir(index)
        files, folders, dependencies = self._tree_walk(index)
        changed, touched = [], False
        # What a run installed is removed: a test that installs the package it could not load
        # would have every later test find that package, at this commit and at every commit
        # that shares the install. A package a run removed is not installed again; the path
        # says so.
        known = record['dependencies']
        for folder, installed in dependencies.items():
            link = record['files'].get(folder, {}).get('link')
            if link is not None and not ((top/folder).is_symlink() and os.readlink(top/folder) == link):
                # The link to the install was replaced: it is put back below, and what stands in its place goes.
                continue
            if folder not in known:
                if not (top/folder).is_symlink():
                    shutil.rmtree(top/folder, ignore_errors=True)
                    changed.append(folder+'/')
                continue
            for name in sorted(set(installed)-set(known[folder])):
                path = top/folder/name
                if path.is_dir() and not path.is_symlink():
                    # Checkouts that share the install may remove it at the same time.
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)
                changed.append(f'{folder}/{name}')
            changed.extend(f'{folder}/{name} (removed, not put back)' for name in sorted(set(known[folder])-set(installed)))
        # A dependency folder that is a link is one of the files below and is linked again.
        changed.extend(f'{folder}/ (removed, not put back)' for folder in sorted(set(known)-set(dependencies))
                       if folder not in record['files'])
        for relative in sorted(set(files)-set(record['files'])):
            (top/relative).unlink(missing_ok=True)
            changed.append(relative)
        # A folder the build did not leave goes with what is in it, unless tests are placed
        # under it (the developer test folder of t at a commit that has no such folder any
        # more): that one stays, and what else a run put into it went above or goes below.
        placed = [os.path.relpath(path, top)+'/' for path in self._outside(index)]
        for relative in sorted(set(folders)-set(record['folders'])):
            if (top/relative).is_dir() and not any(path.startswith(relative+'/') for path in placed):
                shutil.rmtree(top/relative)
                changed.append(relative+'/')
        for relative in record['folders']:
            self._folder(top/relative, top)
        for relative, entry in record['files'].items():
            path, stat = top/relative, files.get(relative)
            if entry.get('other'):
                continue
            if 'link' in entry:
                if stat is not None and stat_module.S_ISLNK(stat.st_mode) and os.readlink(path) == entry['link']:
                    continue
            elif stat is not None and stat_module.S_ISREG(stat.st_mode):
                if self._signature(stat) == entry['stat']:
                    continue
                if (stat.st_size == entry['stat'][0] and stat_module.S_IMODE(stat.st_mode) == entry['stat'][3]
                        and self._blob(path) == entry['blob']):
                    # Rewritten with the same content: nothing to put back.
                    entry['stat'], touched = self._signature(stat), True
                    continue
            self._put_back(index, relative, entry, record)
            touched = True
            changed.append(relative)
        if touched:
            write_json(self._tree_record(index), record)
        return sorted(changed)

    @staticmethod
    def _folder(path, top):
        """Make `path` a folder again, also where a run left a file in its place or in a parent's."""
        for parent in [*reversed(path.relative_to(top).parents[:-1]), path.relative_to(top)]:
            folder = top/parent
            if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
                folder.unlink()
            folder.mkdir(exist_ok=True)

    def _put_back(self, index, relative, entry, record):
        top = self.checkout_dir(index)
        path = top/relative
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
        self._folder(path.parent, top)
        if 'link' in entry:
            os.symlink(entry['link'], path)
            return
        if entry['git']:
            with path.open('wb') as stream:
                result = subprocess.run(['git', '-C', str(self.repo), 'cat-file', 'blob', entry['blob']], stdout=stream)
            if result.returncode != 0:
                raise JavaScriptError(f'Cannot restore {relative} of checkout {index} from the repository')
        else:
            source = self._tree_kept(index)/relative
            if not source.is_file():
                raise JavaScriptError(f'Cannot restore {relative} of checkout {index}: its copy is missing')
            shutil.copyfile(source, path)
        os.chmod(path, entry['stat'][3])
        os.utime(path, ns=(entry['stat'][1], entry['stat'][1]))
        if self._blob(path) != entry['blob']:
            raise JavaScriptError(f'Restored {relative} of checkout {index} is not the recorded file')
        entry['stat'] = self._signature(os.lstat(path))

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

    @staticmethod
    def linkable(name, sources):
        """{dependency name: its folder} of what a test folder links from `sources`, the first source first.

        Not the package itself (`name`), which is linked to the checkout, and not
        the dot entries of a dependency folder.
        """
        found = {}
        for source in sources:
            if not source.is_dir():
                continue
            for entry in sorted(source.iterdir()):
                if entry.name.startswith('.'):
                    continue
                if entry.name.startswith('@') and entry.is_dir():
                    for scoped in sorted(entry.iterdir()):
                        found.setdefault(f'{entry.name}/{scoped.name}', scoped)
                else:
                    found.setdefault(entry.name, entry)
        found.pop(name, None)
        return found

    @staticmethod
    def opened(path):
        """Turn a folder that is a link into a folder of links to what it leads to.

        Entries can then be added beside them without writing where the link
        leads. A module found through such a folder is the same file as
        through the link.
        """
        if path.is_symlink():
            target = Path(os.path.realpath(path))
            path.unlink()
            path.mkdir()
            if target.is_dir():
                for entry in sorted(target.iterdir()):
                    (path/entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
        return path

    @staticmethod
    def gone(path):
        """Remove what is at a path, a link as the link."""
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)

    @staticmethod
    def in_the_way(place, listed):
        """What a node_modules folder has where a link is to stand.

        An entry of that name, and a file Node loads for the name before it
        looks at a folder: the name with one extension (`widget.js` for
        `widget`; which extensions are tried depends on the loaders a test
        registers). `listed` keeps the entries of the folders looked at, as
        they were before any link was put there.
        """
        parent = place.parent
        if parent not in listed:
            listed[parent] = sorted(os.listdir(parent)) if parent.is_dir() else []
        prefix = place.name+'.'
        return [parent/name for name in listed[parent]
                if name == place.name or (name.startswith(prefix) and '.' not in name[len(prefix):] and (parent/name).is_file())]

    @staticmethod
    def module_folders(folder):
        """The node_modules folders a test folder has for its own files, its top one first.

        Not those inside a node_modules folder: no test file is resolved from there.
        """
        found = []
        for here, directories, _ in os.walk(folder):
            if 'node_modules' in directories:
                found.append(Path(here)/'node_modules')
                directories.remove('node_modules')
        return sorted(found, key=lambda path: (len(path.parts), path))

    def kept_names(self, folder, names):
        """What a test folder keeps in the way of links of these names, as paths below it.

        In its top node_modules, where the links stand, and in one further
        down, which Node looks in first for the test files beside it.
        """
        listed = {}
        return sorted(path.relative_to(folder).as_posix() for modules in self.module_folders(folder)
                      for name in names for path in self.in_the_way(modules/name, listed))

    def clear_names(self, folder, names):
        """Remove what a test folder keeps further down in the way of links of these names (see `kept_names`).

        A folder that is a link is opened first, so nothing is removed where it leads.
        """
        for modules in self.module_folders(folder):
            if modules == folder/'node_modules':
                continue  # where the links stand: link_modules cleared their places
            listed = {}
            for name in names:
                kept = self.in_the_way(modules/name, listed)
                if kept:
                    self.opened(modules)
                    if (modules/name).parent != modules:
                        self.opened((modules/name).parent)
                    for path in kept:
                        self.gone(path)

    def link_modules(self, folder, root, sources, keep=False):
        """A test folder's own node_modules: the package itself and frozen test dependencies.

        With `keep`, the node_modules the folder has already stays: the modules
        a repository keeps in its test folder, frozen with the developer tests.
        One that is a link becomes a folder of links (see `opened`). A kept
        module with the name of a dependency, or of the package, gives way to
        the link (see `in_the_way`), which is all there was under that name
        before modules were kept. Node would take a file of the kept one and go on to the
        dependency for a `require` it cannot answer (an `import` stops at the
        kept one); here both would have to be one folder, and a merge of the
        two loads files of one through the manifest of the other.

        Returns the names of the dependencies it linked.
        """
        modules = folder/'node_modules'
        if keep and os.path.lexists(modules):
            self.opened(modules)
        elif modules.is_symlink():
            modules.unlink()
        elif modules.exists():
            shutil.rmtree(modules)
        modules.mkdir(parents=True, exist_ok=True)
        name = self.package_name(root)
        linked = self.linkable(name, sources)
        listed = {}
        for full, entry in {**linked, name: root}.items():
            place = modules/full
            if place.parent != modules:  # a scope folder: a kept one stays, as a folder
                if place.parent.is_dir():
                    self.opened(place.parent)
                else:
                    self.gone(place.parent)
                    place.parent.mkdir()
            for kept in self.in_the_way(place, listed):
                self.gone(kept)
            place.symlink_to(entry.resolve(), target_is_directory=entry.is_dir())
        return sorted(linked)

    def copy_kept_modules(self, sha, folder, target):
        """Copy what a commit keeps in node_modules folders below a folder of the package.

        The files and links the commit tracks there (modules a test folder
        brings along for its tests to load, which no install makes) are written
        below `target` from the tree of the commit, not from the checkout: an
        install may have added to such a folder, a checkout whose test folder
        was replaced by the developer tests of t no longer has them, and an
        archive of the commit leaves out what is marked `export-ignore`.
        Returns their paths below the folder.
        """
        base = PurePosixPath(self.package_path(folder))
        listing = subprocess.run(['git', '-C', str(self.repo), 'ls-tree', '-r', '-z', sha, '--', str(base)], capture_output=True)
        kept = []
        if listing.returncode == 0:
            for entry in listing.stdout.split(b'\0'):
                head, _, path = entry.partition(b'\t')
                fields = head.split()
                if len(fields) == 3 and fields[0] in (b'100644', b'100755', b'120000'):
                    relative = PurePosixPath(os.fsdecode(path)).relative_to(base)
                    if 'node_modules' in relative.parts:
                        kept.append((relative, fields[0], fields[2]))
        if not kept:
            return []
        blobs = subprocess.run(['git', '-C', str(self.repo), 'cat-file', '--batch'], input=b''.join(blob+b'\n' for _, _, blob in kept),
                               capture_output=True, check=True).stdout
        at = 0
        for relative, mode, blob in kept:
            end = blobs.index(b'\n', at)
            size = int(blobs[at:end].split()[2])
            data = blobs[end+1:end+1+size]
            at = end+1+size+1
            place = target/relative
            place.parent.mkdir(parents=True, exist_ok=True)
            if mode == b'120000':
                os.symlink(os.fsdecode(data), place)
            else:
                place.write_bytes(data)
                place.chmod(0o755 if mode == b'100755' else 0o644)
        return sorted(relative.as_posix() for relative, _, _ in kept)

    def anchor_modules(self):
        """The dependencies of t, which the developer tests of t are linked to at every commit.

        The checkout of t is put on record first: while it is extracted and
        built again its dependencies are not there, and a test folder placed
        then would be left without them. Where the checkout links to an install
        that commits share, this is that install and not the link: a test
        running at t can replace the link for as long as it runs.
        """
        record = self.recorded(0)
        folder = self.root(0)/'node_modules'
        link = record['files'].get(os.path.relpath(folder, self.checkout_dir(0)), {}).get('link')
        return Path(link) if link else folder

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
        # The checkout of t before this one: its dependencies are what the tests are linked to.
        source = self.anchor_modules()
        self.recorded(index)
        root = self.root(index)
        frozen = self.exp/'dev/js-tests-t'
        digest = self.frozen_tests_digest()
        target = root/self.js['test_dir']
        marker = root/'.survival-dev-tests.json'
        placed = read_json(marker, {})
        # Placed tests are used again only with every dependency of t linked and there: a
        # folder placed while t had none, or whose links lead nowhere now, is placed again.
        if (placed.get('sha256') == digest and target.is_dir()
                and placed.get('links') == sorted(self.linkable(self.package_name(root), [source]))
                and all((target/'node_modules'/name).exists() for name in placed['links'])):
            return target
        if target.is_symlink():
            target.unlink()
        elif target.exists():
            shutil.rmtree(target)
        shutil.copytree(frozen, target, symlinks=True)
        if not (target/'package.json').exists():
            kind = read_json(self.exp/'dev/js-tests-t.json').get('module_type', 'commonjs')
            write_json(target/'package.json', dict(type=kind))
        links = self.link_modules(target, root, [source], keep=True)
        self.clear_names(target, [*links, self.package_name(root)])
        write_json(marker, dict(sha256=digest, links=links))
        return target

    def place_generated(self, index, group, files):
        """Copy a group's generated test files into the checkout; return their placed paths."""
        self.recorded(index)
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
    def run_tests(self, index, label, runner, base, files, production, *, coverage=True, ui='bdd', alone=False, restore=True,
                  test_timeout=None):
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

        test_timeout takes the place of runner.timeouts.test_class as the
        timeout Mocha gives a test or hook that sets none and as the time after
        which a run that starts nothing is stopped (survive with
        survival.test_timeout). The limit of the whole run is not taken from it.

        The run starts from the checkout as its build left it and leaves it so
        (restore_tree): what a file wrote into the package is put back after
        every file that runs alone, otherwise after the group, whose files run
        as the project's own command runs them. `restored` lists what was put
        back, per file ('*' for a group, None for what an earlier run left).
        With restore=False the caller does that itself, around runs that share
        the checkout at the same time.

        `outside` holds the production lines that ran outside every test (while
        the files and the package loaded, in hooks), by process: {key: {'files':
        the test files of the process, 'lines': [[file, line]]}}. Processes with
        the same lines share one entry, so a group of files that each run alone
        and load the same package keeps those lines once. A process that was
        stopped wrote none.

        `ended` holds the tests that ran to their end and whose verdict the
        harness withheld because the process then exited early: {id: row}, with
        no state and no lines.

        Returns {'units': {id: row}, 'load_errors': {file: message},
        'timeouts': [file], 'crashes': {file: excerpt}, 'restored': [...],
        'outside': {...}, 'ended': {id: row}}.
        """
        runs = self.work/'runs'/label
        if runs.exists():
            shutil.rmtree(runs)
        runs.mkdir(parents=True)
        result = dict(units={}, load_errors={}, timeouts=[], crashes={}, restored=[], outside={}, ended={})
        if not files:
            return result

        def put_back(file=None):
            paths = self.restore_tree(index) if restore else []
            if paths:
                result['restored'].append(dict(file=file, paths=paths))

        put_back()
        batch = None
        if runner != 'tap' and not alone:
            batch = self._harness(index, runs/'all', runner, base, files, production, coverage, ui, test_timeout)
            if batch['done']:
                self._merge(result, batch)
                put_back('*')
                return result
        # A test that hangs or kills the process hides the rest of the batch.
        for number, file in enumerate(files):
            relative = Path(file).relative_to(base).as_posix()
            # A run of one file was that file alone already.
            single = batch if batch is not None and len(files) == 1 else self._harness(
                index, runs/f'file-{number}', runner, base, [file], production, coverage, ui, test_timeout)
            self._merge(result, single)
            if alone:
                put_back(relative)
            if not single['done']:
                if single['exit'] in ('timeout', 'stalled'):
                    result['timeouts'].append(relative)
                else:
                    result['crashes'][relative] = single['excerpt']
        if not alone:
            put_back('*')
        return result

    @staticmethod
    def _merge(result, run):
        for row in run['units']:
            result['units'].setdefault(row['id'], row)
        result['load_errors'].update(run['load_errors'])
        for row in run['ended']:
            result['ended'].setdefault(row['id'], row)
        if run['outside'] is not None:
            key = hashlib.sha256(json.dumps(run['outside']).encode()).hexdigest()
            result['outside'].setdefault(key, dict(files=[], lines=run['outside']))['files'].extend(run['files'])

    def _harness(self, index, folder, runner, base, files, production, coverage, ui='bdd', test_timeout=None):
        folder.mkdir(parents=True, exist_ok=True)
        usual = self.config['runner']['timeouts']['test_class']
        limit = test_timeout or usual
        root = self.root(index)
        runtime = self.runtime()
        spec = dict(root=str(root.resolve()), production=production, runner=runner, base=str(base),
                    files=[str(f) for f in files], out=str(folder/'events.jsonl'),
                    timeout_ms=limit*1000, coverage=coverage,
                    mocha=str(runtime/'node_modules/mocha'), ui=ui)
        write_json(folder/'spec.json', spec)
        Path(spec['out']).unlink(missing_ok=True)
        # The limit of the whole run guards the process, not a test: a shorter
        # limit for tests does not shorten it, so a file of many tests that
        # each finish in time is not cut short.
        timeout = max(limit, usual)*max(len(files), 1)+60
        timeout = min(timeout, self.config['runner']['timeouts']['build']*4)
        # The harness writes a record whenever a file starts to load and a test
        # or hook starts, so a run that writes nothing for longer than one test
        # may take is stuck in a test that will not end.
        quiet = limit+STALL_GRACE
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
                    files=[Path(f).relative_to(base).as_posix() for f in files],
                    outside=next((e['lines'] for e in events if e.get('event') == 'outside'), None),
                    ended=[e for e in events if e.get('event') == 'ended'],
                    done=any(e.get('event') == 'done' for e in events), exit=run['exit_code'],
                    excerpt=tail(folder/'output.log', 2000))

    def release(self, index):
        """Remove a checkout; its node_modules is a link into the shared install store."""
        target = self.checkout_dir(index)
        if target.exists():
            shutil.rmtree(target)
        self.forget_tree(index)
        (self.work/'checkout-records'/f'{index}.json').unlink(missing_ok=True)
