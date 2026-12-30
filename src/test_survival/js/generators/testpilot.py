"""TestPilot through its authors' tool (testpilot2) for JavaScript packages.

The tool is copied into the experiment, built there, and run on a copy
of the package at t: first with no time budget, which writes the API it
explores and makes no model call; then on the functions of that API that
the scope files define, in one process or, with params.workers, in that many
side by side, each on its share of the functions. Its model client posts OpenAI-style chat requests to the
endpoint in TESTPILOT_LLM_API_ENDPOINT, here OpenRouter's. The tests it writes
(passing or not) are the round's sources; every test in them is counted.

One change is applied to the copy: a response choice without text content is
skipped instead of being kept as a null completion.
"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import shutil
import subprocess
import threading
from urllib.parse import urlsplit, urlunsplit

from ...config import legacy_stage_hash, stage_hash
from ...generators.base import RoundResult
from ...io import atomic_text, now, read_json, write_json
from ...model.credentials import _read
from ...model.openrouter import ENDPOINT
from ...model.request import request_options
from ...pipeline import log
from ..adapter import JavaScriptAdapter, JavaScriptError
from .context import check_saved, explored_access, fingerprint, focal

# Every change to the author tool lives on the tool/testpilot2-runtime branch of the fork
# Hamjoon/testpilot2 (null completions, the single-test template sentence about the require
# lines, a request for each completion, a documentation example without a comment, quotes
# in a test title, a reply without a choice); the experiment builds the checkout unchanged. A null completion crashes
# upstream testpilot2, so a checkout without that change is refused. Upstream sends one
# request for a prompt whatever --numCompletions says, so a checkout without that change is
# refused when more than one completion is asked for. Upstream has no way to add a field to
# its requests, so a checkout without that change is refused when model.request is configured.
RUNTIME = 'tool/testpilot2-runtime branch of https://github.com/Hamjoon/testpilot2'
NULL_HANDLED = 'content === null'
EACH_COMPLETION_REQUESTED = 'checkNrCompletions'
# The environment variable the runtime branch reads the fields of model.request from.
REQUEST_OPTIONS = 'TESTPILOT_LLM_REQUEST_OPTIONS'
# What testpilot2 prints, once, for a request that got no answer after its attempts.
FAILED_REQUEST = 'Failed to get completions: '
# What testpilot2 prints when its time limit ends the run before every function was taken.
OUT_OF_TIME = re.compile(r'Time limit reached, (\d+) worklist items ignored\.')
# How the targets are chosen, recorded with a generation: a generation saved under another rule is not reused
# and no round is added to it. Every change to the rule changes this text.
TARGETS = 'explored functions that a scope file defines, each one function for testpilot2 and for a test'
TEMPLATES = {'singletest': 'templates/template-singletest.hb', 'suite': 'templates/template.hb'}


def repository(url):
    """The checkout's origin without credentials, query or fragment: it is written to result files."""
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return url  # a local path or scp-like user@host:path, which carries no password
    host = parts.netloc.rpartition('@')[2]
    return urlunsplit((parts.scheme, host, parts.path, '', ''))


class TestPilotJavaScript:
    def __init__(self, exp, config, generator):
        self.exp, self.config, self.group = exp, config, generator
        self.params = generator['params']
        self.adapter = JavaScriptAdapter(exp, config)
        self.work = exp/'work/js/testpilot'/generator['name']

    def tool(self):
        """Copy and build the author tool once."""
        source = Path(self.group['tool_path'])
        target = self.work/'tool'
        git = lambda *args: subprocess.run(['git', '-C', str(source), *args], text=True, capture_output=True)
        head, status = git('rev-parse', 'HEAD'), git('status', '--porcelain')
        for result, what in ((head, 'rev-parse HEAD'), (status, 'status')):
            if result.returncode != 0:
                raise JavaScriptError(f'testpilot2 at {source} must be a readable Git checkout (git {what}: '
                                      f'{result.stderr.strip()}); use the {RUNTIME}')
        commit, dirty = head.stdout.strip(), status.stdout.strip()
        # A checkout without an origin remote is allowed; its origin is recorded as empty.
        remote = git('remote', 'get-url', 'origin')
        origin = repository(remote.stdout.strip()) if remote.returncode == 0 else ''
        if NULL_HANDLED not in (source/'src/chatmodel.ts').read_text():
            raise JavaScriptError(f'testpilot2 at {commit[:7]} does not handle null completions; use the {RUNTIME}')
        if self.params['completions'] > 1 and EACH_COMPLETION_REQUESTED not in (source/'src/chatmodel.ts').read_text():
            raise JavaScriptError(f'testpilot2 at {commit[:7]} gets one completion for a prompt whatever params.completions '
                                  f'({self.params["completions"]}) says; use the {RUNTIME}')
        if request_options(self.config['model']) and REQUEST_OPTIONS not in (source/'src/chatmodel.ts').read_text():
            raise JavaScriptError(f'testpilot2 at {commit[:7]} cannot send the fields of model.request; use the {RUNTIME}')
        marker = read_json(target/'survival-build.json', {})
        # A build is reused only when it came unchanged from this clean checkout. Builds made
        # before the runtime branch carry the adapter's own patch ("changes") and are rebuilt.
        if (marker.get('commit') == commit and marker.get('origin') == origin and not dirty
                and not marker.get('source_dirty') and 'changes' not in marker and (target/'benchmark/run.js').is_file()):
            return target, marker
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source, target, ignore=shutil.ignore_patterns('.git', 'node_modules', 'dist'))
        logs = self.exp/'results/js-logs'
        for command, name in ((['npm', 'ci', '--no-audit', '--no-fund'], 'testpilot-install'),
                              (['npx', 'tsc', '-p', 'src'], 'testpilot-build-src'),
                              (['npx', 'tsc', '-p', 'benchmark'], 'testpilot-build-benchmark')):
            result = self.adapter.execute(command, target, logs/f'{name}.log', self.config['runner']['timeouts']['build'])
            if result['exit_code'] != 0:
                raise JavaScriptError(f'Building testpilot2 failed: {name}; see {result["log"]}')
        marker = dict(commit=commit, origin=origin, source_dirty=bool(dirty), built=now())
        write_json(target/'survival-build.json', marker)
        return target, marker

    def package_copy(self, name='package'):
        """The package at t, copied: the tool writes its validation folders into it."""
        target = self.work/name
        if target.exists():
            shutil.rmtree(target)
        # As its build left it: a run that was stopped in the checkout can have left it changed.
        self.adapter.restore_tree(0)
        shutil.copytree(self.adapter.root(0), target, symlinks=True,
                        ignore=shutil.ignore_patterns('.survival-generated', '.survival-dev-tests.json'))
        return target

    def environment(self, key):
        variables = {'TESTPILOT_LLM_API_ENDPOINT': ENDPOINT,
                     'TESTPILOT_LLM_AUTH_HEADERS': json.dumps({'Authorization': 'Bearer '+key})}
        extra = request_options(self.config['model'])
        if extra:
            variables[REQUEST_OPTIONS] = json.dumps(extra)
        environment = self.adapter.environment(variables)
        if not extra:
            # The tool reads this variable itself: one set where test-survival was started is not
            # a setting of the experiment, and what it held would be sent with no record of it.
            environment.pop(REQUEST_OPTIONS, None)
        return environment

    def run_tool(self, tool, package, output, key, extra, log_name, timeout, **how):
        command = ['node', str(tool/'benchmark/run.js'), '--outputDir', str(output), '--package', str(package),
                   '--snippets', 'doc', '--numSnippets', str(self.params['max_snippets']),
                   '--snippetLength', str(self.params['snippet_lines']), '--maxTokens', str(self.params['max_tokens']),
                   '--temperatures', str(self.params['temperature']), '--numCompletions', str(self.params['completions']),
                   '--model', self.config['model']['name'],
                   '--template', TEMPLATES[self.params.get('template', 'singletest')],
                   '--retryTemplate', 'templates/retry-template.hb', *extra]
        log_path = self.exp/'results/js-logs'/f'{self.group["name"]}-{log_name}.log'
        result = self.adapter.execute(command, tool, log_path, timeout, env=self.environment(key), **how)
        scrub(log_path, key)
        scrub(output, key)
        return result

    def run_generation(self, tool, key, directory, output, selected):
        """Generate for the selected functions; returns (output folder, result of the run) for each process.

        testpilot2 takes its functions one after another. With params.workers above one they are dealt
        out in turn, in the order explored, to that many processes: each has its own copy of the package
        (the tool writes its validation folders there), its own output folder under `output` and the whole
        time limit. What is asked for a function does not depend on the process that takes it. A process
        that fails stops the others, since no round is saved without all of them."""
        limit = self.params.get('time_limit', 18000)
        count = processes(self.group, len(selected))
        if count == 1:
            package = self.package_copy()
            return [(output, self.run_tool(tool, package, output, key, ['--api', str(directory/'api.json'), '--timeLimit', str(limit)],
                                           'generate', limit+600))]
        parts = []
        for index in range(count):
            name = f'part-{index+1:02d}'
            write_json(directory/'api-parts'/f'{name}.json', selected[index::count])
            parts.append((name, self.package_copy(f'package-{name}')))
        stop = threading.Event()

        def run(part):
            name, package = part
            try:
                result = self.run_tool(tool, package, output/name, key,
                                       ['--api', str(directory/'api-parts'/f'{name}.json'), '--timeLimit', str(limit)],
                                       f'generate-{name}', limit+600, stop=stop)
            except BaseException:
                stop.set()
                raise
            if result['exit_code'] != 0 or not (output/name/'report.json').is_file():
                stop.set()
            return output/name, result

        with ThreadPoolExecutor(max_workers=count) as pool:
            try:
                return list(pool.map(run, parts))
            except BaseException:
                # An interrupted run must not leave the other processes asking the model.
                stop.set()
                raise

    def generate(self, round_no):
        label = f'round{round_no}'
        directory = self.exp/'generated'/self.group['name']/label
        if read_json(directory/'generation.json') is not None:
            records = read_json(directory/'generation.json')
            check_saved(records, fingerprint(focal(self.exp, self.config)), directory/'generation.json')
            check_targets(self.exp, self.group)
            check_runs(self.exp, self.config, self.group)
            return RoundResult(files=[self.exp/f for f in records['files']], calls=records['calls'])
        directory.mkdir(parents=True, exist_ok=True)
        key = _read(self.config['model'])
        if not key:
            raise RuntimeError('KEY_MISSING')
        tool, build = self.tool()
        context = focal(self.exp, self.config)
        package = self.package_copy()
        explore = self.work/'explore'
        result = self.run_tool(tool, package, explore, key, ['--timeLimit', '0'], 'explore', self.config['runner']['timeouts']['build'])
        if result['exit_code'] != 0 or not (explore/'api.json').is_file():
            raise JavaScriptError('testpilot2 API exploration failed; see '+result['log'])
        api = json.loads((explore/'api.json').read_text())
        # A target is an explored function that a scope file defines, whatever path
        # the package exposes it by: a function, a class, a method, a nested one.
        defined = explored_access(self.exp, self.config, context, explore/'api.json')
        if defined is None:
            raise JavaScriptError(f'The package {context["package"]} did not load from a test folder, so the scope '
                                  'files of the functions testpilot2 explored are not known')
        selected = [entry for entry in api if entry['accessPath'] in defined]
        targets = [dict(path=entry['accessPath'], file=defined[entry['accessPath']]) for entry in selected]
        write_json(directory/'api-explored.json', api)
        write_json(directory/'api.json', selected)
        write_json(directory/'api-scope.json', targets)
        log(self.exp, f'generate: {self.group["name"]} {label}: {len(selected)} of {len(api)} explored functions are defined '
                      f'in {len({target["file"] for target in targets})} of {len(context["modules"])} scope files', self.config)
        output = directory/'testpilot-output'
        # What a run that stopped here left is not an answer of this one.
        shutil.rmtree(output, ignore_errors=True)
        shutil.rmtree(directory/'api-parts', ignore_errors=True)
        runs = self.run_generation(tool, key, directory, output, selected)
        # A process stopped because another failed is not the one to look at, unless there is no other.
        failing = [result for folder, result in runs if result['exit_code'] not in (0, 'stopped')
                   or (result['exit_code'] == 0 and not (folder/'report.json').is_file())]
        failing += [result for folder, result in runs if result['exit_code'] == 'stopped']
        if failing:
            raise JavaScriptError('testpilot2 generation failed; see '+failing[0]['log'])
        # testpilot2 records its prompts, not its requests: it sends one request for each completion of a
        # prompt, goes on after one that got no answer, and says so in its output. Two equal answers are
        # two requests that succeeded, so the number of distinct answers says nothing about failures,
        # except that no answer at all, to any prompt, is no request that succeeded: that also holds for
        # a tool that does not report every such request (a null completion is an answer, the empty one).
        listed, failed, left, logs = [], 0, 0, ', '.join(result['log'] for folder, result in runs)
        for folder, result in runs:
            shutil.rmtree(folder/'coverageData', ignore_errors=True)
            prompts = read_json(folder/'prompts.json', {})
            listed += [prompt for prompt in prompts.get('prompts', []) if isinstance(prompt, dict)] if isinstance(prompts, dict) else []
            printed = (self.exp/result['log']).read_text(errors='replace').splitlines()
            failed += sum(line.startswith(FAILED_REQUEST) for line in printed)
            left += sum(int(match.group(1)) for match in map(OUT_OF_TIME.fullmatch, printed) if match)
        requests = len(listed)*self.params['completions']
        if (failed and failed >= requests) or (requests and not any(prompt.get('completions') for prompt in listed)):
            # Nothing is saved as a round: the next run asks again.
            raise JavaScriptError(f'testpilot2 got no answer to any of its {requests} requests ({failed} reported as failed); '
                                  f'see {logs}')
        # testpilot2 writes one file for one test source, whatever prompts gave it. A process knows only
        # its own tests, so a source that several of them wrote is taken once here, from the first: the
        # round's files are those one process would have written. The output folders keep every copy.
        files, written, repeated = [], set(), 0
        for folder, result in runs:
            # Every process numbers its tests from zero, so a test of one of several carries its folder's name.
            prefix = '' if folder == output else folder.name+'-'
            for test in sorted((folder/'tests').glob('*.js')):
                source = test.read_bytes()
                if source in written:
                    repeated += 1
                    continue
                written.add(source)
                target = directory/'sources'/(prefix+test.name)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(test, target)
                files.append(str(target.relative_to(self.exp)))
        calls = ([dict(status='ok', source='testpilot2 prompts.json, one request for each completion')] * (requests-failed)
                 + [dict(status='failed', source=f'testpilot2 output, "{FAILED_REQUEST.strip()}"')] * failed)
        if failed:
            log(self.exp, f'generate: {self.group["name"]} {label}: {failed} of {requests} requests got no answer', self.config)
        if left:
            log(self.exp, f'generate: {self.group["name"]} {label}: testpilot2 reached its time limit (params.time_limit) with '
                          f'{left} of {len(selected)} functions not asked for', self.config)
        reports = [str((folder/'report.json').relative_to(directory)) for folder, result in runs]
        record = dict(tool_commit=build['commit'], tool_origin=repository(build.get('origin', '')), api=len(selected), explored=len(api), targets=TARGETS,
                      files=files, calls=calls, finished=now(),
                      processes=len(reports), time_limit=self.params.get('time_limit', 18000),
                      **(dict(report=reports[0]) if len(reports) == 1 else dict(reports=reports, repeated_sources=repeated)),
                      **(dict(out_of_time=left) if left else {}),
                      **(dict(request=request_options(self.config['model'])) if request_options(self.config['model']) else {}),
                      context=fingerprint(context))
        write_json(directory/'generation.json', record)
        return RoundResult(files=[self.exp/f for f in files], calls=calls)


def other_rule(exp, generator):
    """The saved rounds of this group whose targets were chosen by another rule."""
    return [record for record in sorted((Path(exp)/'generated'/generator['name']).glob('round*/generation.json'))
            if (read_json(record) or {}).get('targets') != TARGETS]


def every(groups):
    """The rerun to name when several groups have rounds that cannot be kept."""
    return (f'other groups have rounds that cannot be kept either ({", ".join(groups)}); --group takes one group, so rerun '
            'generate with --force and without --group, which generates every group of the experiment again')


def check_targets(exp, generator, groups=(), rule=other_rule, did='chose its targets by another rule'):
    """Stop instead of keeping a round of this group whose targets were chosen by another rule.

    `groups` names every group of the experiment that has such a round, when the caller
    knows them. One run generates one group again or all of them, so with several such
    groups the rerun to name is the one for all: naming one group would stop at the next.
    The groups can also be ones whose rounds check_runs refuses. `rule` finds the rounds of
    another rule: this module's for a TestPilot group, KTester's for a KTester group. A KTester
    round is also not kept when its files were repaired by another rule: `rule` finds those
    rounds then, and `did` says it."""
    records = rule(exp, generator)
    if not records:
        return
    if len(groups) > 1:
        raise RuntimeError(f'Saved generation in {records[0]} {did}; {every(groups)}')
    raise RuntimeError(f'Saved generation in {records[0]} {did}; rerun generate with '
                       f'--group {generator["name"]} --force to generate that group again')


def processes(generator, functions):
    """How many testpilot2 processes generate for that many functions: no more than functions."""
    return max(1, min(generator['params'].get('workers', 1), functions))


def check_runs(exp, config, generator, groups=()):
    """Stop instead of keeping a saved round of this group that this configuration would not make.

    `groups` names every group of the experiment with a round that cannot be kept, as for
    check_targets: with several the rerun to name is the one for all groups.

    The number of processes and the time limit decide which functions a run reaches before the
    limit. A round made by another number of processes is not kept beside or in place of one of
    this configuration, and a round that ran out of time is not the round of another time limit.
    A round saved before these were recorded was made by one process, whatever params.workers
    said, and does not say what limit it had or whether it reached every function: it is kept
    only while the group's rounds are those of this very configuration."""
    name, limit = generator['name'], generator['params'].get('time_limit', 18000)
    again = f'rerun generate with --group {name} --force to generate that group again' if len(groups) <= 1 else every(groups)
    saved = (read_json(Path(exp)/'generated'/name/'rounds.json') or {}).get('config_hash')
    unchanged = saved in (stage_hash(config, 'generate', name), legacy_stage_hash(config, 'generate', name))
    for path in sorted((Path(exp)/'generated'/name).glob('round*/generation.json')):
        record = read_json(path)
        if not isinstance(record, dict):
            continue
        made, now_ = record.get('processes', 1), processes(generator, record.get('api', 0))
        if made != now_:
            raise RuntimeError(f'Saved generation in {path} was made by {made} testpilot2 process(es), and params.workers '
                               f'now gives {now_}; {again}')
        if 'time_limit' not in record:
            if not unchanged:
                raise RuntimeError(f'Saved generation in {path} does not say what time limit it had or whether it reached '
                                   f'every function, and the configuration of {name} is not the one its rounds were made with; {again}')
        elif record.get('out_of_time') and record['time_limit'] != limit:
            raise RuntimeError(f'Saved generation in {path} ran out of time at params.time_limit {record["time_limit"]}, '
                               f'which is now {limit}; {again}')


def scrub(path, key):
    """Remove the credential from anything the tool wrote, should it ever print it."""
    path = Path(path)
    targets = [path] if path.is_file() else [p for p in path.rglob('*') if p.is_file()] if path.is_dir() else []
    for target in targets:
        try:
            data = target.read_bytes()
        except OSError:
            continue
        if key.encode() in data:
            target.write_bytes(data.replace(key.encode(), b'KEY_OK (value never logged)'))
    return path
