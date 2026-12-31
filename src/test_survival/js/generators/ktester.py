"""KTester (Ke et al.) rebuilt for JavaScript.

The author tool works on Java only: its code analysis and its test-class
editing run on the JVM (Spoon, JavaParser). This module follows the tool's
five steps for each focal function with the same prompts, rewritten for
JavaScript, Mocha and Node's assert module:

1. test class framework: the model completes a Mocha file skeleton with hooks;
2. multi-view test case design: condition, input/output and exception cases,
   asked in this order, each prompt seeing the cases already designed, merged
   by group as the author tool merges them;
3. test method transformation: the model writes test code for all cases;
4. integration: the generated tests are inserted into the framework's suite;
5. repair: the file runs at t; load errors get rule repairs, then model repairs
   with the error output, up to `fix_tries` attempts; after half the attempts a
   file that still fails to load loses the tests around the error; a file is
   repaired no further once nine in ten of its tests pass, the author tool's
   pass rate, and keeps the tests that fail, also one that timed out; a file
   that is repaired further first loses its tests that timed out; the version
   with the highest pass rate is kept, with the tests of it that still fail.

tree-sitter replaces the author tool's AST analysis (see jsast.py).

The author tool tests the methods a Java test can call. Here a function is a
target when a test can reach it: by a name the scope lists, through its own
module file where a test can load that file and otherwise through the package
(see context.reach), or, for a function of a scope file that the scope lists
under no name, by a path of properties through the package (context.reach_path).
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from importlib.resources import files
import json
import math
import os
from pathlib import Path
import re

from ...config import KTESTER_REPAIR_RULE
from ...generators.base import RoundResult
from ...io import atomic_text, read_json, write_json
from ...model.openrouter import OpenRouter
from ...pipeline import log
from ..adapter import GENERATED_DIR, JavaScriptAdapter
from . import jsast
from .context import (check_saved, digested, fingerprint, focal, literal, module_access, package_access, package_paths, path_name,
                      reach, reach_path)
from .extraction import code_block, json_block

TEMPLATES = files('test_survival.js.generators').joinpath('templates')
VIEWS = ('condition', 'io', 'exception')
MAX_TOKENS = 16384  # when params.max_tokens is not written
PASS, LOAD, RUN = 'pass', 'load-error', 'run-error'
# The share of a file's tests that pass at t from which the file is taken as passed and repaired no further: the author
# tool's, which reports a test class as an execution error only when `passrate<0.9` (see KTESTER_REPAIR_RULE).
PASS_RATE = 0.9
# The rule that chose a round's targets. A round of another rule is not kept beside a round of this one.
# A round says its rule in a file of its own, beside its records: a round can have no target and so no record.
TARGETS = 'functions a test reaches by a name the scope lists or by a path through the package'
RULE = 'targets.json'
# The round says there too how far its files are repaired (`repair`), from its first step: the rule decides which
# version of a file is kept and which model calls are made for it, so a record, a file or a call of a round of
# another rule is none of this one's, and such a round is not gone on with or kept (see repaired_here).


def template(name, **values):
    text = TEMPLATES.joinpath(f'ktester-{name}.txt').read_text()
    return re.sub(r'\{(\w+)\}', lambda m: values[m.group(1)] if m.group(1) in values else m.group(0), text)


EXTENSIONS = ('.js', '.json', '.node')


def path_parts(path):
    """Path components without leading ./ and ../ (extensions kept)."""
    parts = [p for p in path.replace('\\', '/').split('/') if p not in ('', '.')]
    while parts and parts[0] == '..':
        parts.pop(0)
    return parts


def names_focal(spec, module_file, exists=None):
    """True when a relative specifier resolves to the focal module.

    The specifier is resolved the way Node resolves it (X, X.js, X.json,
    X.node, X/index.js, ...), aligned with the end of the focal module's path:
    an explicit extension or index must name the focal file itself, and an
    omitted one matches only when no earlier candidate exists (`exists(path)`,
    relative to the package root). At least two components are required
    unless the module path has only one, so `../src/mean.js` matches
    `src/mean.js` but `../fixtures/mean.js`, `../src/mean.cjs` or a bare
    `./mean` do not.
    """
    if not spec.startswith('.'):
        return False
    exists = exists or (lambda path: False)
    parts, focal = path_parts(spec), path_parts(module_file)
    if not parts or len(parts) < min(2, len(focal)):
        return False
    if spec.endswith('/'):
        candidates = [parts+['index'+ext] for ext in EXTENSIONS]
    else:
        candidates = [parts, *(parts[:-1]+[parts[-1]+ext] for ext in EXTENSIONS),
                      *(parts+['index'+ext] for ext in EXTENSIONS)]
    for number, candidate in enumerate(candidates):
        if len(candidate) <= len(focal) and focal[-len(candidate):] == candidate:
            prefix = focal[:-len(candidate)]
            earlier = candidates[:number]
            return not any(exists('/'.join(prefix+c)) for c in earlier)
    return False


def node_resolver(folder):
    """resolve(spec) -> the file Node loads for `spec` from `folder`, or None.

    Uses Node's own resolver (require.resolve), which does not run the module.
    """
    import subprocess
    cache = {}
    script = ("const path = require('path');"
              "try { console.log(require.resolve(process.argv[1], { paths: [process.argv[2]] })); }"
              "catch (error) { process.exit(3); }")

    def resolve(spec):
        if spec not in cache:
            run = subprocess.run(['node', '-e', script, spec, str(folder)], capture_output=True, text=True, timeout=60)
            cache[spec] = run.stdout.strip() if run.returncode == 0 and run.stdout.strip() else None
        return cache[spec]
    return resolve


def retarget_requires(code, values, module_file, exists=None, resolve=None, focal_path=None):
    """Load the focal module the way the test was told to, not by a relative path.

    Generated tests run from their own folder, where a relative path to the
    project's source file (`../src/mean.js`) does not resolve, and the
    measured code is the package each commit builds. Like the author tool's
    import fixing, this rule runs before any model repair, and it edits only
    require calls found by tree-sitter (never strings or comments). A test
    that loads the module file itself (`values['holder']` is `module`) gets
    that file's specifier in the require call, whatever it is bound to. A test
    that goes through the package:
    - `const mean = require('../src/mean')` used only as a call becomes
      `require('<package>')<member>`, the function as the package exposes it;
    - used through members (`stats.mean(...)`), a destructuring pattern, or
      `require(...).member`: the require call becomes `require('<package>')`;
    - any other use is ambiguous and left to the repair loop.
    A specifier that Node resolves from the test's location (`resolve`) is
    rewritten only when it resolves to the focal file (`focal_path`); one that
    loads another file is kept. Only an unresolved specifier is matched by
    path (`names_focal`).
    """
    declarations = jsast.require_declarations(code)  # tree-sitter tolerates syntax errors
    data = code.encode()
    edits = []
    package = json.dumps(values['package']).replace('"', "'")
    for item in declarations:
        target = resolve(item['spec']) if resolve is not None and item['spec'].startswith('.') else None
        if target is not None:
            if focal_path is None or os.path.realpath(target) != os.path.realpath(focal_path):
                continue
        elif not names_focal(item['spec'], module_file, exists):
            continue
        if values.get('holder') == 'module':
            edits.append((item['start'], item['end'], f"require({values['specifier']})"))
            continue
        if item['binding'] in ('pattern', 'member'):
            edits.append((item['start'], item['end'], f'require({package})'))
            continue
        uses = jsast.identifier_uses(code, item['name'])
        if uses['called'] and not uses['member'] and not uses['other']:
            edits.append((item['start'], item['end'], f"require({package}){values['member']}"))
        elif uses['member'] and not uses['called']:
            edits.append((item['start'], item['end'], f'require({package})'))
    for start, end, text in sorted(edits, reverse=True):
        data = data[:start]+text.encode()+data[end:]
    return data.decode()


class TestCases:
    """The author tool's FormattedTestcase: cases merged by group, duplicates by input dropped."""

    def __init__(self):
        self.groups = {}

    def merge(self, data):
        found = []

        def collect(item):
            if isinstance(item, dict):
                if isinstance(item.get('cases'), list) and item['cases']:
                    found.append(item)
                else:
                    for value in item.values():
                        collect(value)
            elif isinstance(item, list):
                for value in item:
                    collect(value)
        collect(data)
        for group in found:
            name = group.get('group', 'unnamed')
            existing = self.groups.setdefault(name, [])
            for case in group['cases']:
                if not isinstance(case, dict):
                    continue
                inputs = case.get('input') if isinstance(case.get('input'), list) else []
                key = json.dumps(inputs, sort_keys=True, default=str)
                if all(json.dumps(c.get('input') if isinstance(c.get('input'), list) else [], sort_keys=True, default=str) != key
                       for c in existing):
                    existing.append(case)

    def to_list(self):
        return [dict(group=name, cases=cases) for name, cases in self.groups.items()]

    def __str__(self):
        return json.dumps(self.to_list(), indent=2, ensure_ascii=False)


def json_safe(value):
    """`value` with NaN and infinities as the JavaScript names ("NaN", "Infinity", "-Infinity").

    Models write them in JavaScript cases (mean([]) is NaN), Python's JSON
    parser accepts them, and strict JSON files cannot hold them.
    """
    if isinstance(value, float) and not math.isfinite(value):
        return 'NaN' if math.isnan(value) else ('Infinity' if value > 0 else '-Infinity')
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_safe(item) for item in value]
    return value


def dependency_context(root, module):
    """Signatures of the functions a module imports from sibling files (the author tool's context)."""
    source = module['source']
    context = {}
    for entry in jsast.imports(source):
        specifier = entry['source'] or ''
        if not specifier.startswith('.'):
            continue
        base = (root/module['file']).parent/specifier
        target = next((p for p in (base, base.with_suffix('.js'), base/'index.js') if p.is_file()), None)
        if target is None:
            continue
        signatures = jsast.signatures(target.read_text())
        for local, imported in entry['names'].items():
            name = local if imported == 'default' else imported
            signature = signatures.get(name) or (next(iter(signatures.values())) if imported == 'default' and len(signatures) == 1 else None)
            if signature:
                context[f'{local} ({target.relative_to(root).as_posix()})'] = signature
    return context


def render_context(context):
    if not context:
        return ''
    return '\n@input{context information}\n'+''.join(f'{key}: \n{value}\n' for key, value in context.items())+'\n'


def begun(directory):
    """Whether a round has model calls, records or test files."""
    return any((directory/part).is_dir() and any((directory/part).iterdir()) for part in ('runs', 'records', 'sources'))


def said_files(exp, directory):
    """{id: test file from the round's folder} of the targets of a saved round, None when it does not say them.

    A round of this version says them in its rule file from its first step. One
    of the version before said only the rule, and only when it ended: its
    targets and files are those of its records. A round that says another rule
    or none, or that rule and neither, says nothing this version can go by.
    """
    said = read_json(directory/RULE)
    if not (isinstance(said, dict) and said.get('rule') == TARGETS):
        return None
    if isinstance(said.get('files'), dict):
        return said['files']
    records = read_json(directory/'generation.json')
    if not isinstance(records, list):
        return None
    found, folder = {}, Path(directory).relative_to(exp)
    for record in records:
        try:
            found[record['id']] = Path(record['file']).relative_to(folder).as_posix() if record.get('file') else None
        except ValueError:
            found[record['id']] = record['file']
    return found if len(found) == len(records) else None


def repaired_here(directory):
    """Whether a saved round says the repair rule of this version.

    A round of a version that repaired a file until every test of it passed
    says none. Its records hold the files that rule kept, which are other files
    wherever a version passed at nine in ten, and the calls it made beyond that.
    """
    said = read_json(directory/RULE)
    return isinstance(said, dict) and said.get('repair') == KTESTER_REPAIR_RULE


def other_repair(exp, generator):
    """The saved rounds of this group whose files were repaired by another rule.

    A round that ended is named by its `generation.json`, and is one of them
    when it has a record: one that found no target repaired nothing. A round
    that was begun and did not end is named by its folder: it is found here,
    before any group generates, and not only when its own group is reached.
    """
    found = []
    for directory in sorted(path for path in (Path(exp)/'generated'/generator['name']).glob('round*') if path.is_dir()):
        ended = directory/'generation.json'
        if (read_json(ended) if ended.exists() else begun(directory)) and not repaired_here(directory):
            found.append(ended if ended.exists() else directory)
    return found


def answer_limit(generator):
    """The longest answer this group asks for in one request."""
    return generator['params'].get('max_tokens', MAX_TOKENS)


def answered_within(directory, limit):
    """Whether every model call of a saved round was sent with this answer limit.

    The saved requests say it. A round without any says it in its rule file, and
    one of a version whose limit was fixed says nothing: it was made with that limit.
    """
    sent = {(read_json(path) or {}).get('max_tokens') for path in (directory/'runs').rglob('request.json')}
    if not sent:
        said = read_json(directory/RULE)
        sent = {said.get('max_tokens', MAX_TOKENS) if isinstance(said, dict) else MAX_TOKENS}
    return sent == {limit}


def other_limit(exp, generator):
    """The saved rounds of this group, ended or not, that were generated with another answer limit.

    An answer cut off at the limit of then would be taken for one of the limit of now.
    """
    limit = answer_limit(generator)
    return [directory for directory in sorted((Path(exp)/'generated'/generator['name']).glob('round*'))
            if directory.is_dir() and begun(directory) and not answered_within(directory, limit)]


def apart(paths):
    """Whether no two of these test files (from a round's folder) are one, also for a file system that does not tell case apart."""
    places = [(stored(Path(path).parent.name), stored(Path(path).name)) for path in paths if path]
    return len(set(places)) == len(places)


def other_rule(exp, generator):
    """The saved rounds of this group whose targets were chosen or named by another rule.

    A round saved before rounds said their rule is one of them, also one that
    found no target: the rule of this version can find targets where that one
    found none. So is a round of the version that gave two targets one test
    file where their names differ in case only.
    """
    def chosen_here(directory):
        placed = said_files(exp, directory)
        return placed is not None and apart(placed.values())
    return [record for record in sorted((Path(exp)/'generated'/generator['name']).glob('round*/generation.json'))
            if not chosen_here(record.parent)]


def stored(ident):
    """What two targets must differ in for their files to be different files.

    A target's id names its model calls, its record and the folder its file is
    repaired in, there with every character outside letters, digits, `_`, `.`
    and `-` written as `_`; a file system can also take two names that differ
    in case only for one.
    """
    return re.sub(r'[^A-Za-z0-9_.-]', '_', ident).casefold()


# A file system takes 255 bytes for one name. A target's id is part of longer names
# (`ktester-repair-<id>-<attempt>`, `<id>.json.<random>.tmp`), the name of its test file
# of `<name>.test.js.<random>.tmp`, and its module's key is a folder.
ID_BYTES = 180
NAME_BYTES = 120


def fitted(name, limit=ID_BYTES):
    """`name` when it has at most `limit` bytes, else what of it fits with a digest of all of it, in letters a folder name keeps."""
    if len(name.encode()) <= limit:
        return name
    plain = re.sub(r'[^A-Za-z0-9_.-]', '_', name)
    return f'{plain[:limit-17]}-{hashlib.sha256(name.encode()).hexdigest()[:16]}'


def identified(targets):
    """(name, id) of each target, for (module key, function name, path keys or None) in the order of the round.

    The name is what the target's test file goes by in its module's folder: a
    function the scope lists by its name and one that has only a path by the
    path (context.path_name). The id is the module key and this name joined by
    `.` (see fitted for one that is too long to be part of a file name).
    Neither the id nor the test file, the module's folder and the name, is
    that of a target before it in the round, also for a file system that does
    not tell case apart: both parts of an id can hold dots (`src.a` with
    `b.calc`, `src.a.b` with `calc`), and two ids that were cut differ in
    their digests where their names may not. A target that would share either
    gets a digest in its name.
    """
    taken, found = set(), []

    def places(key, stem):
        return {('id', stored(fitted(f'{key}.{stem}'))), ('file', stored(fitted(key)), stored(stem))}

    for key, name, keys in targets:
        whole = [name] if keys is None else keys
        stem = name if keys is None else path_name(keys)
        if len(stem.encode()) > NAME_BYTES:
            stem = digested(whole)
        length = 8
        while places(key, stem) & taken:
            if length > 64:
                raise RuntimeError(f'No file name tells the function {name} of {key} from the targets before it')
            stem, length = digested(whole, length), length+4
        taken |= places(key, stem)
        found.append((stem, fitted(f'{key}.{stem}')))
    return found


class KTesterJavaScript:
    def __init__(self, exp, config, generator):
        self.exp, self.config, self.group = exp, config, generator
        self.params = generator['params']
        self.adapter = JavaScriptAdapter(exp, config)

    def request(self, temperature=None):
        return dict(temperature=self.params['temperature'] if temperature is None else temperature,
                    max_tokens=answer_limit(self.group))

    def generate(self, round_no):
        label = f'round{round_no}'
        directory = self.exp/'generated'/self.group['name']/label
        directory.mkdir(parents=True, exist_ok=True)
        context = focal(self.exp, self.config)
        modules, exposed = module_access(self.exp, self.config, context), package_access(self.exp, self.config, context)
        # A function is a target when a name leads a test to it: through its own
        # module file where a test can load that, otherwise through the package.
        # A name listed twice is one target.
        # A function the scope file defines under no name the scope lists is a target
        # when a path of properties through the package leads to it; the prompts call
        # it by that path.
        paths = package_paths(self.exp, self.config, context)
        targets, seen = [], set()
        for module in context['modules']:
            for function in module['functions']:
                how = reach(context, module, function, modules.get(module['key']), exposed.get(module['key'], ()))
                if how is not None and (module['key'], function['name']) not in seen:
                    seen.add((module['key'], function['name']))
                    targets.append((module, function, how, None))
        for module in context['modules']:
            for path in paths.get(module['key'], ()):
                called = '.'.join(path['keys']) or context['package']
                targets.append((module, dict(name=called, access=None, aliases=[]), reach_path(context, module, path), path['keys']))
        # Every target of the round has its id before the first model call: the id names
        # its calls, its record and the folder its test file is repaired in.
        named = identified([(module['key'], function['name'], keys) for module, function, _, keys in targets])
        placed = {ident: f'sources/{fitted(module["key"])}/{stem}.test.js' for (module, _, _, _), (stem, ident) in zip(targets, named)}
        # A round says its rule, its targets and their files from its first step. A round of this
        # group that was begun and does not say these ids and files, this one or another, was
        # begun by a version that chose or named its targets another way: its calls and records
        # would not be found under the ids of this one and would be made again, and a file of
        # its could be that of two targets. Every round is looked at before the first model
        # call of this one, since a run goes through the rounds before the one it stopped in.
        for other in sorted(path for path in directory.parent.glob('round*') if path.is_dir()):
            if begun(other) and said_files(self.exp, other) != placed:
                raise RuntimeError(
                    f'{other.relative_to(self.exp)} was begun by a version that chose or named its targets by another rule, so '
                    'the model calls it made cannot be matched to the targets of this one and none is made beside them; '
                    f'rerun generate with --group {self.group["name"]} --force to generate the group again')
            # Nor is a round gone on with that was begun under another repair rule, with or without records yet: a
            # record of its would be taken as it is, with the file that rule kept, and a target without one would
            # be repaired by this rule from calls made by that one. The generate stage stops at such a round before
            # any group generates (other_repair); this is for a generator that is run without it.
            if begun(other) and not repaired_here(other):
                raise RuntimeError(
                    f'{other.relative_to(self.exp)} was begun by a version that repaired its files by another rule (this one '
                    'repairs a file no further once nine in ten of its tests pass), so the files it kept and the model calls it '
                    f'made are not those of this rule; rerun generate with --group {self.group["name"]} --force to generate '
                    'the group again')
            # Nor is one whose answers had another limit (other_limit, for a generator run without the stage).
            if begun(other) and not answered_within(other, answer_limit(self.group)):
                raise RuntimeError(
                    f'{other.relative_to(self.exp)} was generated with another params.max_tokens; rerun generate with '
                    f'--group {self.group["name"]} --force to generate the group again')
        write_json(directory/RULE, dict(rule=TARGETS, repair=KTESTER_REPAIR_RULE, max_tokens=answer_limit(self.group),
                                        targets=len(targets), files=placed))
        # A generation is reused only for the same source and the same way of reaching
        # the function. Every saved one is checked before the first model call.
        jobs = []
        for (module, function, how, _), (stem, ident) in zip(targets, named):
            function = dict(function, stem=stem, ident=ident)
            made_from = fingerprint(context, dict(module, reach=dict(loads=how['loads'], variable=how['variable'], call=how['call'])))
            saved = read_json(directory/'records'/f'{ident}.json')
            if saved is not None:
                check_saved(saved, made_from, directory/'records'/f'{ident}.json')
            jobs.append((saved, made_from, module, function, how))
        self.client = OpenRouter(self.config['model'], exp=self.exp)
        # So is the first call of every target that was started and has no record yet:
        # its prompt is known before any response, and the later calls follow from it.
        for saved, _, module, function, how in jobs:
            started = directory/'runs'/function['ident']/'init'
            if saved is None and (started/'request.json').exists():
                try:
                    self.client.verify(self.setup(module, function, how, context)[-1], self.request(), started)
                except RuntimeError as error:
                    raise RuntimeError(f'Model calls saved in {started.parent} were made for another prompt; '
                                       'rerun generate with --force to generate again') from error
        # Repairs of several targets run at once in the checkout of t, so it is not put back
        # after each of them (that would take a file from under a test of another target):
        # it is before the first and after the last, for what is measured there later.
        self.adapter.restore_tree(0)
        try:
            with ThreadPoolExecutor(max_workers=self.params['workers']) as pool:
                records = list(pool.map(lambda job: job[0] or self.process(directory, context, *job[1:]), jobs))
        finally:
            self.adapter.restore_tree(0)
        write_json(directory/'generation.json', records)
        return RoundResult(files=[self.exp/r['file'] for r in records if r['file']], calls=[c for r in records for c in r['calls']])

    def call(self, folder, prompt, calls, temperature=None):
        record, text = self.client.complete(prompt, self.request(temperature), folder)
        calls.append(record)
        atomic_text(folder/'prompt.md', prompt)
        return text

    def setup(self, module, function, how, context):
        """What the prompts of one target are filled with, and its first prompt."""
        root = self.adapter.root(0)
        # The suite is named as the package exposes the function, or by the function's name.
        values = dict(method_name=function['name'], class_name=module['file'], class_code=module['source'].rstrip(),
                      package=context['package'], suite_title=literal('.'.join(how['keys'] or ()) or function['name']), **how)
        dependencies = dependency_context(root, module)
        rendered_context = render_context(dependencies)
        return root, values, dependencies, rendered_context, template('init', context=rendered_context, **values)

    def process(self, directory, context, made_from, module, function, how):
        ident = function['ident']
        runs = directory/'runs'/ident
        calls = []
        root, values, dependencies, rendered_context, first = self.setup(module, function, how, context)
        # Step 1: test class framework.
        response = self.call(runs/'init', first, calls)
        framework = code_block(response)
        if not framework or jsast.has_error(framework) or jsast.suite_body(framework) is None:
            framework = template('init', **values).split('```javascript\n')[-1].split('```')[0]
        # Step 2: multi-view test case design.
        cases = TestCases()
        for view in VIEWS:
            response = self.call(runs/f'cases-{view}', template(view, cases_json=str(cases), **values), calls)
            cases.merge(json_block(response))
        write_json(runs/'cases.json', json_safe(cases.to_list()))
        # Step 3: test method transformation.
        response = self.call(runs/'gencode', template('gencode', initial_class=framework.rstrip(), cases_json=str(cases),
                                                       context=rendered_context, **values), calls)
        generated = code_block(response) or ''
        # Step 4: integration.
        try:
            code, added = jsast.insert_tests(framework, generated)
        except Exception:  # noqa: BLE001 - a malformed response leaves the framework
            code, added = framework, []
        # The file is evaluated at the same relative location it is screened
        # and measured at, so relative requires resolve the same way.
        file = directory/'sources'/fitted(module['key'])/f'{function["stem"]}.test.js'
        location = file.relative_to(directory.parent).as_posix()
        measured = root/GENERATED_DIR/self.group['name']/location
        rule = dict(exists=lambda path: (root/path).is_file(), resolve=node_resolver(measured.parent),
                    focal_path=root/module['file'])
        code = retarget_requires(code, values, module['file'], **rule)
        # Step 5: repair.
        code, history = self.repair(runs, ident, code, values, dependencies, calls, module['file'], rule, location)
        atomic_text(file, code)
        record = dict(id=ident, module=module['file'], function=function['name'], file=str(file.relative_to(self.exp)),
                      cases=sum(len(c) for c in cases.groups.values()), integrated_tests=len(added), repair=history,
                      calls=calls, status='ok' if all(c['status'] == 'ok' for c in calls) else 'model-error',
                      reach=dict(holder=how['holder'], loads=how['loads'], call=how['call']), context=made_from)
        write_json(directory/'records'/f'{ident}.json', record)
        log(self.exp, f'generate: {self.group["name"]} {directory.name} {ident}: {len(added)} tests integrated; '
                      f'repair {len(history)-2} attempts, kept pass rate {history[-1]["passrate"]}', self.config)
        return record

    # Evaluation at t ------------------------------------------------------
    def evaluate(self, ident, code, attempt, location):
        group = 'ktester-repair-'+re.sub(r'[^A-Za-z0-9_.-]', '_', ident)
        scratch = self.exp/'work/js/ktester-repair'/group/f'attempt-{attempt}.test.js'
        atomic_text(scratch, code)
        base, placed = self.adapter.place_generated(0, group, {location: scratch})
        production = self.adapter.production_files(self.adapter.root(0))
        run = self.adapter.run_tests(0, f'ktester-repair/{group}-{attempt}', 'mocha', base, [placed[location]], production,
                                     coverage=False, restore=False)
        if run['load_errors']:
            return LOAD, next(iter(run['load_errors'].values())), -1.0, []
        if run['timeouts'] or run['crashes']:
            return RUN, 'The test file did not finish: '+(next(iter(run['crashes'].values()), '') or 'timeout'), 0.0, []
        units = list(run['units'].values())
        if not units:
            return RUN, 'No test ran.', 0.0, []
        failing = [u for u in units if u['state'] != 'pass']
        # The share itself, not rounded: it decides whether the file passed and which version is kept,
        # and 0.89996 is neither a pass nor as good as nine in ten for being written 0.9.
        rate = (len(units)-len(failing))/len(units)
        if rate >= PASS_RATE:
            # Its failing tests stay, also one that timed out: only a file that is repaired further loses those.
            return PASS, '', rate, []
        feedback = '\n\n'.join(f'Test "{u["title"]}" failed:\n{u["message"]}' for u in failing)[:6000]
        return RUN, feedback, rate, failing

    @staticmethod
    def rule_repair(code, values):
        """Rules for load errors: the requires every generated file needs.

        The require of the code under test is added when the file uses its
        variable and neither loads that specifier nor declares the name itself.
        """
        lines = []
        if not re.search(r"require\(\s*['\"](node:)?assert['\"]\s*\)", code):
            lines.append("const assert = require('assert');")
        name = re.escape(values['variable'])
        if (not re.search(r"require\(\s*['\"]"+re.escape(values['loads'])+r"['\"]\s*\)", code)
                and re.search(r'(?<![\w$.])'+name+r'(?![\w$])', code)
                and not re.search(r'\b(?:const|let|var|function|class)\s+'+name+r'(?![\w$])', code)):
            lines.append(f"const {values['variable']} = require({values['specifier']});")
        return ('\n'.join(lines)+'\n'+code) if lines else code

    @staticmethod
    def remove_failing(code, titles):
        spans = [(t['start'], t['end']) for t in jsast.tests(code) if t['title'] in titles]
        return jsast.remove(code, spans) if spans else code

    @staticmethod
    def remove_at_line(code, message):
        match = re.search(r'\.test\.js:(\d+)', message or '')
        if not match:
            return code
        line = int(match.group(1))
        spans = [(t['start'], t['end']) for t in jsast.tests(code) if t['line'] <= line <= t['end_line']]
        return jsast.remove(code, spans) if spans else code

    def repair(self, runs, ident, code, values, dependencies, calls, module_file, rule, location):
        tries = self.params['fix_tries']
        half = tries // 2
        attempt = 0
        flag, feedback, rate, failing = self.evaluate(ident, code, attempt, location)
        versions = [dict(code=code, flag=flag, passrate=rate)]
        count = 0
        while flag != PASS and count < tries:
            if flag == LOAD:
                ruled = self.rule_repair(code, values)
                if ruled != code:
                    code = ruled
                    attempt += 1
                    flag, feedback, rate, failing = self.evaluate(ident, code, attempt, location)
            if flag != PASS:
                timed_out = [u['title'].split(' > ')[-1] for u in failing if 'Timeout of' in (u.get('message') or '')]
                if timed_out:
                    code = self.remove_failing(code, set(timed_out))
                    attempt += 1
                    flag, feedback, rate, failing = self.evaluate(ident, code, attempt, location)
                    if flag == PASS:
                        count += 1
                        versions.append(dict(code=code, flag=flag, passrate=rate))
                        break
                kind = 'repair-load' if flag == LOAD else 'repair-run'
                context = json.dumps(dependencies, indent=2) if flag == LOAD else render_context(dependencies)
                response = self.call(runs/f'repair-{count}', template(kind, code_to_fix=code.rstrip(), feedback=feedback, context=context,
                                                                       usage=values['usage']),
                                     calls)
                repaired = code_block(response)
                if repaired:
                    code = retarget_requires(repaired, values, module_file, **rule)
                attempt += 1
                flag, feedback, rate, failing = self.evaluate(ident, code, attempt, location)
                if flag == LOAD and count >= half:
                    cleaned = self.remove_at_line(code, feedback)
                    if cleaned != code:
                        attempt += 1
                        cflag, cfeedback, crate, cfailing = self.evaluate(ident, cleaned, attempt, location)
                        if crate > rate:
                            code, flag, feedback, rate, failing = cleaned, cflag, cfeedback, crate, cfailing
            versions.append(dict(code=code, flag=flag, passrate=rate))
            count += 1
        # The first of the versions with the highest pass rate, as the author tool: by the share of tests that passed, which
        # the history writes to four places. Two versions written alike can differ, and the one kept is the better.
        best = max(range(len(versions)), key=lambda i: (versions[i]['passrate'], -i))
        history = [dict(flag=v['flag'], passrate=round(v['passrate'], 4)) for v in versions]
        for number, version in enumerate(versions):
            atomic_text(runs/'versions'/f'{number}.test.js', version['code'])
        return versions[best]['code'], [*history, dict(chosen=best, **history[best])]
