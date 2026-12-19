"""TestPilot through its authors' tool (testpilot2) for JavaScript packages.

The tool is copied into the experiment, built there, and run twice on a copy
of the package at t: first with no time budget, which writes the API it
explores and makes no model call; then on that API restricted to the scope
modules' functions. Its model client posts OpenAI-style chat requests to the
endpoint in TESTPILOT_LLM_API_ENDPOINT, here OpenRouter's. The tests it writes
(passing or not) are the round's sources; every test in them is counted.

One change is applied to the copy when the checkout lacks it: a response
choice without text content is skipped instead of being kept as a null
completion. A checkout that already handles a null content (a fork that
committed its own fix) is built unchanged.
"""
import json
from pathlib import Path
import shutil
import subprocess

from ...generators.base import RoundResult
from ...io import atomic_text, now, read_json, write_json
from ...model.credentials import _read
from ...model.openrouter import ENDPOINT
from ...pipeline import log
from ..adapter import JavaScriptAdapter, JavaScriptError
from .context import check_saved, fingerprint, focal

NULL_CONTENT = ('      const content = choice.message.content;\n      completions.add(content);',
                '      const content = choice.message.content;\n      if (typeof content === "string") completions.add(content);')
# A checkout whose own code already keeps a null content out of the completions.
NULL_CONTENT_HANDLED = (NULL_CONTENT[1], 'if (content === null)')
TEMPLATES = {'singletest': 'templates/template-singletest.hb', 'suite': 'templates/template.hb'}


class TestPilotJavaScript:
    def __init__(self, exp, config, generator):
        self.exp, self.config, self.group = exp, config, generator
        self.params = generator['params']
        self.adapter = JavaScriptAdapter(exp, config)
        self.work = exp/'work/js/testpilot'/generator['name']

    def tool(self):
        """Copy, patch and build the author tool once."""
        source = Path(self.group['tool_path'])
        target = self.work/'tool'
        commit = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
        dirty = subprocess.check_output(['git', '-C', str(source), 'status', '--porcelain'], text=True).strip()
        marker = read_json(target/'survival-build.json', {})
        if marker.get('commit') == commit and not dirty and (target/'benchmark/run.js').is_file():
            return target, marker
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source, target, ignore=shutil.ignore_patterns('.git', 'node_modules', 'dist'))
        chat = target/'src/chatmodel.ts'
        text = chat.read_text()
        changes = []
        if NULL_CONTENT[0] in text:
            chat.write_text(text.replace(NULL_CONTENT[0], NULL_CONTENT[1]))
            changes.append('skip response choices without text content')
        elif not any(handled in text for handled in NULL_CONTENT_HANDLED):
            raise JavaScriptError('testpilot2 src/chatmodel.ts differs from the expected version; the null-content change cannot be applied')
        logs = self.exp/'results/js-logs'
        for command, name in ((['npm', 'ci', '--no-audit', '--no-fund'], 'testpilot-install'),
                              (['npx', 'tsc', '-p', 'src'], 'testpilot-build-src'),
                              (['npx', 'tsc', '-p', 'benchmark'], 'testpilot-build-benchmark')):
            result = self.adapter.execute(command, target, logs/f'{name}.log', self.config['runner']['timeouts']['build'])
            if result['exit_code'] != 0:
                raise JavaScriptError(f'Building testpilot2 failed: {name}; see {result["log"]}')
        marker = dict(commit=commit, source_dirty=bool(dirty), changes=changes, built=now())
        write_json(target/'survival-build.json', marker)
        return target, marker

    def package_copy(self):
        """The package at t, copied: the tool writes its validation folders into it."""
        target = self.work/'package'
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(self.adapter.root(0), target, symlinks=True,
                        ignore=shutil.ignore_patterns('.survival-generated', '.survival-dev-tests.json'))
        return target

    def environment(self, key):
        return self.adapter.environment({'TESTPILOT_LLM_API_ENDPOINT': ENDPOINT,
                                         'TESTPILOT_LLM_AUTH_HEADERS': json.dumps({'Authorization': 'Bearer '+key})})

    def run_tool(self, tool, package, output, key, extra, log_name, timeout):
        command = ['node', str(tool/'benchmark/run.js'), '--outputDir', str(output), '--package', str(package),
                   '--snippets', 'doc', '--numSnippets', str(self.params['max_snippets']),
                   '--snippetLength', str(self.params['snippet_lines']), '--maxTokens', str(self.params['max_tokens']),
                   '--temperatures', str(self.params['temperature']), '--numCompletions', str(self.params['completions']),
                   '--model', self.config['model']['name'],
                   '--template', TEMPLATES[self.params.get('template', 'singletest')],
                   '--retryTemplate', 'templates/retry-template.hb', *extra]
        log_path = self.exp/'results/js-logs'/f'{self.group["name"]}-{log_name}.log'
        result = self.adapter.execute(command, tool, log_path, timeout, env=self.environment(key))
        scrub(log_path, key)
        scrub(output, key)
        return result

    def generate(self, round_no):
        label = f'round{round_no}'
        directory = self.exp/'generated'/self.group['name']/label
        if read_json(directory/'generation.json') is not None:
            records = read_json(directory/'generation.json')
            check_saved(records, fingerprint(focal(self.exp, self.config)), directory/'generation.json')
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
        # The tool lists a function once, under one of the names the package
        # exports it by (simple-statistics exports mean also as average).
        explored = {entry['accessPath']: entry for entry in api}
        selected, missing = [], []
        for module in context['modules']:
            for function in module['functions']:
                names = [n for n in [function['access'], *function['aliases']] if n]
                found = next((explored[f'{context["package"]}.{n}'] for n in names if f'{context["package"]}.{n}' in explored), None)
                if found is None:
                    missing.extend(f'{context["package"]}.{n}' for n in names[:1])
                elif found not in selected:
                    selected.append(found)
        write_json(directory/'api-explored.json', api)
        write_json(directory/'api.json', selected)
        log(self.exp, f'generate: {self.group["name"]} {label}: {len(selected)} of {len(api)} explored functions in scope'
                      + (f'; not found: {", ".join(missing)}' if missing else ''), self.config)
        package = self.package_copy()
        output = directory/'testpilot-output'
        result = self.run_tool(tool, package, output, key, ['--api', str(directory/'api.json'),
                                                             '--timeLimit', str(self.params.get('time_limit', 18000))],
                               'generate', self.params.get('time_limit', 18000)+600)
        if result['exit_code'] != 0 or not (output/'report.json').is_file():
            raise JavaScriptError('testpilot2 generation failed; see '+result['log'])
        shutil.rmtree(output/'coverageData', ignore_errors=True)
        files = []
        for test in sorted((output/'tests').glob('*.js')):
            target = directory/'sources'/test.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(test, target)
            files.append(str(target.relative_to(self.exp)))
        prompts = read_json(output/'prompts.json', {})
        calls = [dict(status='ok', source='testpilot2 prompts.json')] * len(prompts.get('prompts', [])) if isinstance(prompts, dict) else []
        record = dict(tool_commit=build['commit'], tool_changes=build['changes'], api=len(selected), missing=missing,
                      files=files, calls=calls, report='testpilot-output/report.json', finished=now(),
                      context=fingerprint(context))
        write_json(directory/'generation.json', record)
        return RoundResult(files=[self.exp/f for f in files], calls=calls)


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
