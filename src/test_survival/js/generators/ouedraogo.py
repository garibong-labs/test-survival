"""Ouédraogo et al.'s five prompting techniques for JavaScript modules.

The paper publishes prompts but no tool. The Java version of test-survival
asks for a JUnit 4 file per class; this one asks for a Mocha file per module,
with the same wording otherwise, and adds how the test reaches the functions
(the module's own file under the package name, or the package where a test
cannot load that file), which a Java test in the class's package does not need.
"""
from concurrent.futures import ThreadPoolExecutor
from importlib.resources import files
import time

from ...generators.base import RoundResult
from ...io import atomic_text, read_json, write_json
from ...model.openrouter import OpenRouter
from ...pipeline import log
from .context import focal, module_access, usage
from .extraction import extract

TEMPLATES = files('test_survival.js.generators').joinpath('templates')


def render(technique, module, source):
    template = TEMPLATES.joinpath(f'ouedraogo-{technique}.txt').read_text()
    values = {'{module_name}': module, '{source_code}': source, '{fewshot_example}': TEMPLATES.joinpath('ouedraogo-fewshot.txt').read_text()}
    for key, value in values.items():
        template = template.replace(key, value)
    return template


class OuedraogoJavaScript:
    def __init__(self, exp, config, generator):
        self.exp, self.config, self.group = exp, config, generator

    def generate(self, round_no):
        label = f'round{round_no}'
        directory = self.exp/'generated'/self.group['name']/label
        directory.mkdir(parents=True, exist_ok=True)
        context = focal(self.exp, self.config)
        access = module_access(self.exp, self.config, context)
        jobs = []
        for module in context['modules']:
            name = module['file'].rsplit('/', 1)[-1].rsplit('.', 1)[0]
            source = '```javascript\n'+module['source'].rstrip()+'\n```\n\n'+usage(context, module, access.get(module['key']))
            for technique in self.group['params']['prompts']:
                prompt = render(technique, name, source)
                path = directory/'prompts'/module['key']/f'{technique}.txt'
                if path.exists() and path.read_text() != prompt and (directory/'runs').exists():
                    raise RuntimeError('Cannot change a prompt after its model call')
                atomic_text(path, prompt)
                jobs.append((module['key'], name, technique, prompt, module['file']))
        client = OpenRouter(self.config['model'], exp=self.exp)
        params = self.group['params']

        def call(job):
            key, name, technique, prompt, target = job
            saved = read_json(directory/'records'/f'{key}-{technique}.json')
            folder = directory/'runs'/key/technique
            if saved is not None:
                client.verify(prompt, params, folder)
                return saved
            attempts = []
            for attempt in (1, 2):
                record, text = client.complete(prompt, params, folder if attempt == 1 else folder/'attempt-2')
                log(self.exp, f'generate: {self.group["name"]} {label} {key} {technique} call {attempt} recorded', self.config)
                attempts.append(record)
                if record['status'] == 'ok':
                    break
                if attempt == 1:
                    time.sleep(60)
            extracted = extract(text)
            file = None
            if extracted['code']:
                file = directory/'sources'/key/technique/f'{name}.test.js'
                atomic_text(file, extracted['code'])
            result = dict(module=key, target=target, technique=technique, status=record['status'], attempts=len(attempts),
                          calls=attempts, extraction=extracted['how'], file=str(file.relative_to(self.exp)) if file else None)
            write_json(directory/'records'/f'{key}-{technique}.json', result)
            return result

        with ThreadPoolExecutor(max_workers=params.get('workers', 2)) as pool:
            records = list(pool.map(call, jobs))
        write_json(directory/'generation.json', records)
        return RoundResult(files=[self.exp/r['file'] for r in records if r['file']], calls=[c for r in records for c in r['calls']])
