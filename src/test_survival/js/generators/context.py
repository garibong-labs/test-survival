"""What every JavaScript generator is told about the code under test."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess

from ...io import read_json, write_json
from ..adapter import JavaScriptAdapter

MODULE_ACCESS = Path(__file__).with_name('module-access.js')
PACKAGE_ACCESS = Path(__file__).with_name('package-access.js')
EXPLORED_ACCESS = Path(__file__).with_name('explored-access.js')
DEFINING_FILE = Path(__file__).with_name('defining-file.js')
STATEMENTS = Path(__file__).parents[1]/'runtime/statements.js'
IDENTIFIER = re.compile(r'[A-Za-z_$][A-Za-z0-9_$]*')


# Names a strict CommonJS test cannot declare with `const`: the reserved words, `eval` and `arguments`,
# and the five names a CommonJS file is a function of.
UNDECLARABLE = frozenset("""break case catch class const continue debugger default delete do else enum export extends false finally for
function if import in instanceof new null return super switch this throw true try typeof var void while with implements interface
let package private protected public static yield await eval arguments exports require module __filename __dirname""".split())
# Names a test already uses: Node's assert and Mocha's interface. module-access.js has the same list.
USED = frozenset("""assert describe context it specify before after beforeEach afterEach xdescribe xcontext xit xspecify run""".split())


def variable(package):
    name = re.sub(r'[^A-Za-z0-9_$]', '_', package.split('/')[-1])
    return name if not name[:1].isdigit() else '_'+name


def binding(package):
    """The name a test declares for the loaded package: `variable`, with `_` added until a strict CommonJS test can declare it.

    `const module = require('@scope/module')` does not load, and a package
    called `assert` or `it` would take the name of what every test uses.
    module-access.js chooses a module file's name the same way.
    """
    name = variable(package)
    while name in UNDECLARABLE or name in USED:
        name += '_'
    return name


def access_paths(exposed, name):
    """The names under which `exposed` (name: function name) holds a function, the shortest first."""
    return sorted((p for p, fn in exposed.items() if fn == name), key=lambda p: (p.count('.'), p != name, len(p), p))


def member(keys):
    """JavaScript for the property that a list of keys leads to: `.a`, `['a-b']`, `.a['b.c']`."""
    return ''.join('.'+key if IDENTIFIER.fullmatch(key) else '['+json.dumps(key)+']' for key in keys)


def literal(text):
    """A JavaScript string literal: single-quoted as the prompts write them, escaped where that would not hold the text."""
    return f"'{text}'" if re.fullmatch(r"[^'\\\x00-\x1f\u2028\u2029]*", text) else json.dumps(text)


def sited(function):
    """Whether a helper's entry says which function of its file it is as defining-file.js says it."""
    return (isinstance(function['placed'], bool) and (function['site'] is None or isinstance(function['site'], int))
            and (function['declared'] is None or isinstance(function['declared'], str)))


def probed(answer, specifiers):
    """A module-access answer, or None when it is not what the helper writes."""
    try:
        if (answer['specifier'] in specifiers and IDENTIFIER.fullmatch(answer['variable'])
                and all(isinstance(f['name'], str) and isinstance(f['own'], bool) and all(isinstance(k, str) for k in f['keys'])
                        and sited(f) for f in answer['functions'])):
            return answer
    except (KeyError, TypeError):
        pass
    return None


def listed(function, names):
    """The name among `names`, the ones the scope lists for a file, that the file's function `function` is listed under, or None.

    The scope lists a function of the source; a helper's entry is a function
    the loaded code exposes. Where the entry says which function of the file
    it is (`placed`), it is listed when the scope lists that very function,
    whatever name the exposed function has: a method called `calc` is not the
    declared `calc`, and a function kept under a second key is still the
    declared one. Where it does not say, the exposed function's name decides.
    """
    name = function['declared'] if function['placed'] else function['name']
    return name if name in names else None


def module_key(file):
    return re.sub(r'\.(m|c)?js$', '', file).replace('/', '.')


def module_keys(files):
    """The key of each scope file: module_key, with a digest of the path where two files share one (`a.b.js`, `a/b.js`)."""
    keys = {file: module_key(file) for file in files}
    shared = {key for key, count in Counter(keys.values()).items() if count > 1}
    return {file: key if key not in shared else f'{key}-{hashlib.sha256(file.encode()).hexdigest()[:8]}'
            for file, key in keys.items()}


def focal(exp, config):
    """Scope modules at t with their functions and the package paths that expose them.

    The saved context is reused only for the same anchor, package folder, source
    folders and scope; otherwise it is rebuilt, and a generator whose earlier model
    calls used another prompt stops instead of reusing them.
    """
    path = exp/'population/js-focal.json'
    scope = read_json(exp/'population/scope.json')
    identity = dict(anchor=read_json(exp/'results/anchor.json', {}).get('sha'), module=config['project']['module'],
                    sources=config['javascript']['sources'],
                    scope=[dict(file=row['file'], functions=row['functions']) for row in scope['classes']])
    saved = read_json(path)
    # A context saved while two files could share a key, or with a name for the package that a test cannot declare, is built again.
    if (saved is not None and saved.get('identity') == identity
            and len({module['key'] for module in saved['modules']}) == len(saved['modules'])
            and saved.get('variable') == binding(saved['package'])):
        return saved
    adapter = JavaScriptAdapter(exp, config)
    root = adapter.root(0)
    package = adapter.package_name(root)
    exported = adapter.node('exports.js', root, cwd=root)
    keys = module_keys([row['file'] for row in scope['classes']])
    modules = []
    for row in scope['classes']:
        functions = []
        for name in row['functions']:
            paths = access_paths(exported, name)
            functions.append(dict(name=name, access=paths[0] if paths else None, aliases=paths[1:]))
        modules.append(dict(key=keys[row['file']], file=row['file'], source=(root/row['file']).read_text(),
                            functions=functions))
    result = dict(package=package, variable=binding(package), modules=modules, identity=identity)
    write_json(path, result)
    return result


def prober(exp, config):
    """The checkout at t and a function that runs one of the helpers on it and returns its answer, or None.

    The code is loaded where tests run, the checkout, and resolved from a
    test's folder. What it prints is not read: the helper answers in a file.
    """
    adapter = JavaScriptAdapter(exp, config)
    root = adapter.root(0)
    folder = adapter.work/'module-access'
    adapter.link_modules(folder, root, [])
    out = folder/'answer.json'
    runtime = adapter.runtime()  # the source-map reader that coverage uses
    timeout = config['runner']['timeouts']['compile']

    def ask(helper, *arguments):
        out.unlink(missing_ok=True)
        try:
            subprocess.run(['node', str(helper), str(out), str(folder), str(runtime), *arguments],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                           timeout=timeout, cwd=root, env=adapter.environment())
            return read_json(out)
        except (subprocess.TimeoutExpired, ValueError):
            return None
        finally:
            out.unlink(missing_ok=True)

    return root, ask


def held(found):
    """The paths to use of (keys, own) pairs: those whose last key is a property of its holder itself, when there are any.

    A method is a property of its class's `prototype` and one that every object
    of the class inherits (`pkg.Class.prototype.add`, `pkg.zero.add`): a test is
    told the first, not to call it on an object the package keeps.
    """
    return [keys for keys, own in found if own] or [keys for keys, _ in found]


def shortest(found, name):
    """Lists of keys that lead to the function `name`, the one a test should use first."""
    return sorted(found, key=lambda keys: (len(keys), keys[-1:] != [name], len(member(keys)), keys))


class Unexplored(RuntimeError):
    """The package's functions could not be listed: there is no answer to keep, and none was kept."""


def access(exp, config, context, package=False):
    """How a test reaches the scope functions: `modules` (module_access) and, with `package`, `package` (package_access) and `paths` (package_paths).

    Kept beside the focal context and not in it, so the generations saved for
    that context stay valid, and checked again when the timeout or the install
    and build settings change. The package's part is added when it is first
    asked for and only when the package was explored to the end (see explore).
    """
    path = exp/'population/js-module-access.json'
    timeout = config['runner']['timeouts']['compile']
    # What a checkout at t holds besides the source: how it is installed and built.
    identity = dict(context=context['identity'], timeout=timeout, build=config['project']['build'],
                    javascript=config['javascript'], helper=hashlib.sha256(MODULE_ACCESS.read_bytes()+DEFINING_FILE.read_bytes()).hexdigest(),
                    package_helper=hashlib.sha256(PACKAGE_ACCESS.read_bytes()+DEFINING_FILE.read_bytes()).hexdigest(),
                    listed=hashlib.sha256(STATEMENTS.read_bytes()).hexdigest())
    saved = read_json(path)
    if saved is not None and saved.get('identity') != identity:
        saved = None
    if saved is not None and (not package or 'package' in saved):
        return saved
    root, ask = prober(exp, config)
    if saved is None:
        saved = dict(identity=identity, **probe(context, root, ask))
        write_json(path, saved)
    if package:
        saved = dict(saved, **explore(context, root, ask, saved['tested'], timeout))
        write_json(path, saved)
    return saved


def probe(context, root, ask):
    """`modules`: how a test loads each scope module itself (see module_access); `tested`: where the function begins that each name's target tests there."""
    modules = {}
    # module key -> name -> site: where the function begins that the name's target tests through its module file.
    tested = {}
    for module in context['modules']:
        file = module['file']
        specifiers = [f"{context['package']}/{name}" for name in dict.fromkeys((re.sub(r'\.js$', '', file), file))]
        name = variable(re.sub(r'\.(m|c)?js$', '', file.rsplit('/', 1)[-1]))
        answer = probed(ask(MODULE_ACCESS, str(root/file), name, *specifiers), specifiers)
        if answer is None:
            continue
        functions = []
        scoped = {function['name'] for function in module['functions']}
        for function in module['functions']:
            named = [f for f in answer['functions'] if f['name'] == function['name']]
            found = shortest([f['keys'] for f in named], function['name'])
            mine = [f for f in answer['functions'] if f['own'] and listed(f, scoped) == function['name']]
            declared = shortest([f['keys'] for f in mine], function['name'])
            if declared:
                tested.setdefault(module['key'], {})[function['name']] = next(f['site'] for f in mine if f['keys'] == declared[0])
            functions.append(dict(name=function['name'], call=answer['variable']+member(found[0]) if found else None,
                                  own=answer['variable']+member(declared[0]) if declared else None))
        modules[module['key']] = dict(specifier=answer['specifier'], variable=answer['variable'], functions=functions)
    return dict(modules=modules, tested=tested)


def explore(context, root, ask, tested, timeout):
    """`package` and `paths`: the scope functions the package exposes (see package_access, package_paths).

    package-access.js answers when it is done: with the functions it found, or
    that the package does not load from a test's folder, which leaves no
    function to reach through it. No answer means that it was stopped or ended
    on the way (a getter that takes longer than the compile timeout, a
    package that ends the process). That is not a package without functions:
    Unexplored is raised and nothing is kept, so the next run explores again.
    """
    answer = ask(PACKAGE_ACCESS, context['package'], *(str(root/module['file']) for module in context['modules']))
    names = [{function['name'] for function in module['functions']} for module in context['modules']]
    try:
        exposed = answer['functions'] if answer['loaded'] else []
        whole = isinstance(answer['loaded'], bool) and isinstance(exposed, list) and all(
            isinstance(f['name'], str) and all(isinstance(k, str) for k in f['keys'])
            and all(isinstance(i, int) and 0 <= i < len(names) for i in f['files'])
            and isinstance(f['id'], int) and isinstance(f['own'], bool) and sited(f)
            and all(f[k] is None or isinstance(f[k], int) for k in ('line', 'place')) for f in exposed)
    except (KeyError, TypeError):
        whole = False
    if not whole:
        raise Unexplored(
            f"The functions that the package {context['package']} exposes could not be listed: the helper that loads the package at t "
            f'and follows its properties did not finish within runner.timeouts.compile ({timeout} s), ended on the way or gave no '
            'usable answer. No target was chosen and nothing was saved. Rerun generate; if loading the package and reading its '
            'properties takes longer than the timeout, raise runner.timeouts.compile first.')
    named, loose = {}, {}

    def only_path(key, function):
        # The functions that are one function of the source (`place`) are one target: a closure
        # that every object of a factory has, a function the build put in two places.
        found = loose.setdefault(key, {}).setdefault(function['place'], dict(line=function['line'], found=[]))['found']
        found.append((function['keys'], function['own']))

    for function in exposed:
        for index in function['files']:
            key = context['modules'][index]['key']
            name = listed(function, names[index])
            if name is None:
                # The scope lists this function of the file under no name: it has only its paths.
                only_path(key, function)
            else:
                named.setdefault(key, {}).setdefault(name, []).append(function)
    package = {}
    for key, functions in named.items():
        for name, found in functions.items():
            keys = shortest(held([(function['keys'], function['own']) for function in found]), name)[0]
            package.setdefault(key, []).append(dict(name=name, keys=keys))
            # A name the scope lists is one target, and it tests one function: the one its module
            # file gives a test or else the one these keys lead to. A file can list the name for
            # another function too (`function f` beside `exports.f = function`); that one is a
            # function of the file like any other that has only its paths.
            through_module = tested.get(key, {})
            site = through_module[name] if name in through_module else next(function['site'] for function in found if function['keys'] == keys)
            for function in found:
                if None not in (site, function['site']) and function['site'] != site:
                    only_path(key, function)
    paths = {key: sorted((dict(keys=min(held(function['found']), key=lambda keys: (len(keys), len(member(keys)), keys)), line=function['line'])
                          for function in functions.values()), key=lambda function: function['keys'])
             for key, functions in loose.items()}
    return dict(package=package, paths=paths)


def module_access(exp, config, context):
    """How a test loads each scope module itself, by module key.

    A module has an entry when `require('<package>/<file>')` from a test loads
    that very file at t: the specifier, a variable name a test can declare and,
    for each function, the expression that reaches a function of that name
    through the loaded module (`call`) and the one that reaches the function
    the scope lists under that name (`own`: the module can expose under the
    name another file's function, or another function of this file; see
    `listed`). It has none when the package does not let a test load
    the file (an `exports` map that leaves it out, a source Node cannot load as
    it is, a module that does not load within the compile timeout); a test then
    reaches it through the package.
    """
    return access(exp, config, context)['modules']


def package_access(exp, config, context):
    """The functions the scope lists for each module that the package exposes, by module key: name and keys.

    A listed name is here once, with the keys that lead to the function a test
    should use for it. The package's function belongs to the scope file that defines it: the file
    V8 compiled it from or, for built code, the source its bundle's source map
    names (the same two cases in which coverage is counted in a production
    file). A function defined anywhere else belongs to no module, whatever its
    name.
    """
    return access(exp, config, context, package=True)['package']


def package_paths(exp, config, context):
    """The functions of each scope module that only a path through the package names, by module key.

    A scope file can define a function without declaring a name for it that
    the scope lists: a function expression assigned to a property
    (`pkg.md.create = function () {}`), a method of a class or of an object
    literal. The package still exposes it under a path of properties
    (`pkg.md.create`, `pkg.Class.prototype.method`), the paths testpilot2
    explores. Each such function of the source is here once, with the keys of
    its shortest path and the line of the scope file it begins on (None when a
    bundle's source map names no line). So is a second function a file lists
    a name for, when the name's own target tests the other one. No function
    is here that a listed name's target tests.
    """
    return access(exp, config, context, package=True)['paths']


def explored_access(exp, config, context, api):
    """The scope file that defines each function of a testpilot2 API file, by access path.

    testpilot2 explores the loaded package and names every function it finds by
    a path of properties (`pkg.f`, `pkg.Class.prototype.method`,
    `pkg.rules['a-b'].create`). A path is in the answer when the function it
    leads to is defined by a scope file, as package_access defines it: the path
    maps to that file. None when the package does not load from a test's
    folder within the compile timeout.
    """
    root, ask = prober(exp, config)
    files = [module['file'] for module in context['modules']]
    answer = ask(EXPLORED_ACCESS, context['package'], str(api), *(str(root/file) for file in files))
    try:
        return {f['path']: files[f['file']] for f in answer['functions']
                if isinstance(f['path'], str) and isinstance(f['file'], int) and 0 <= f['file'] < len(files)}
    except (KeyError, TypeError):
        return None


def library_rule(package):
    """What a generated test may import: what every checkout has."""
    return f"Use only Node's built-in modules and the package `{package}` in the test; do not import any other library."


def reach(context, module, function, access=None, exposed=()):
    """How a test of one function loads and calls it, or None when no name leads to the function.

    With `access` (the module's entry of module_access) the test loads the
    module file itself when that module exposes the function this file
    defines. Otherwise it goes through the package, when `exposed` (the
    module's entry of package_access) has the function. `loads` is the
    specifier, `specifier` the same as a JavaScript string literal and
    `member` what follows the loaded value in the call.
    """
    call = next((f['own'] for f in (access or {}).get('functions', []) if f['name'] == function['name']), None)
    keys = next((f['keys'] for f in exposed if f['name'] == function['name']), None)
    if call is not None:
        package, loads, name = context['package'], access['specifier'], access['variable']
        how = f"The test loads the focal module itself, the file `{module['file']}` of the npm package `{package}`, with"
        usage = (f'{how} `const {name} = require({literal(loads)});` and calls the focal function as `{call}`. '
                 + library_rule(package))
        return dict(holder='module', loads=loads, specifier=literal(loads), variable=name, call=call, keys=None,
                    member=call[len(name):], usage=usage)
    return None if keys is None else through_package(context, keys)


def through_package(context, keys, said=''):
    """How a test loads the package and calls the function that `keys` lead to; `said` is told about the function besides."""
    package, name = context['package'], context['variable']
    call = name+member(keys)
    method = ''
    if 'prototype' in keys[:-1]:
        holder = name+member(keys[:len(keys)-1-keys[::-1].index('prototype', 1)])
        method = (f'It is a method of the objects that `{holder}` creates: a test calls it on such an object, '
                  'not through `prototype`. ')
    usage = (f'The test loads the npm package `{package}` with `const {name} = require({literal(package)});` and calls '
             f'the focal function as `{call}`. ' + said + method + library_rule(package))
    return dict(holder='package', loads=package, specifier=literal(package), variable=name, call=call, keys=keys,
                member=call[len(name):], usage=usage)


def digested(keys, length=8):
    """A file name for a list of keys that the keys joined by `.` cannot be: what of them a file name holds, and a digest of them."""
    plain = re.sub(r'[^A-Za-z0-9_.-]', '_', '.'.join(keys)).strip('.')[:120] or 'package'
    return f'{plain}-{hashlib.sha256(json.dumps(keys).encode()).hexdigest()[:length]}'


def path_name(keys, taken=()):
    """The name the files of a function go by that has only a path: the path.

    With a digest of the keys where the path alone would not do as a file name
    or would not tell two functions apart: a key that is not made of letters,
    digits, `_` and `-`, a path of more than 120 characters, or a name in
    `taken`.
    """
    name = '.'.join(keys)
    if keys and name not in taken and len(name) <= 120 and all(re.fullmatch(r'[A-Za-z0-9_-]+', key) for key in keys):
        return name
    return digested(keys)


def reach_path(context, module, path):
    """How a test of a function that has only a path (an entry of package_paths) loads and calls it.

    The function has no name of its own in the module, so the prompt says
    where it is: the line of the focal module it begins on, when that is known.
    """
    lines = module['source'].splitlines()
    line = path.get('line')
    begins = lines[line-1].strip() if isinstance(line, int) and 0 < line <= len(lines) else ''
    said = (f"In the focal module it is the function that begins on the line `{begins}`. "
            if begins and '`' not in begins and len(begins) <= 200 else '')
    return through_package(context, path['keys'], said)


def usage(context, module, access=None):
    """The import instruction a Java prompt does not need: how a test reaches the functions.

    With `access` (the module's entry of module_access) the test loads the
    module file itself, as a Java test reaches its class; without it the test
    goes through the package.
    """
    package = context['package']
    if access:
        holder, functions = 'module', [(f['name'], f['call']) for f in access['functions']]
        lines = [f"The module is the file `{module['file']}` of the npm package `{package}`. Import the module itself with "
                 f"`const {access['variable']} = require({literal(access['specifier'])});` and use Node's built-in `assert` module for assertions."]
    else:
        name = context['variable']
        holder = 'package'
        functions = [(f['name'], None if f['access'] is None else name+('.'+f['access'] if f['access'] else ''))
                     for f in module['functions']]
        lines = [f"The module is part of the npm package `{package}`. Import the package with "
                 f"`const {name} = require('{package}');` and use Node's built-in `assert` module for assertions."]
    reachable = [(function, call) for function, call in functions if call is not None]
    if reachable:
        lines.append(f'Call the functions through the {holder}: '
                     + ', '.join(f'`{function}` as `{call}`' for function, call in reachable) + '.')
    hidden = [function for function, call in functions if call is None]
    if hidden:
        lines.append(f'These functions are not exported by the {holder} and can be tested only through the exported ones: '
                     + ', '.join(f'`{n}`' for n in hidden) + '.')
    lines.append(library_rule(package))
    return '\n'.join(lines)


def fingerprint(context, module=None):
    """What a saved generation was made from: the package and the focal source."""
    data = dict(package=context['package'], variable=context['variable'],
                modules=[module] if module is not None else context['modules'])
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def check_saved(saved, expected, where):
    """Stop instead of reusing a generation made for another package or source."""
    if saved.get('context') != expected:
        raise RuntimeError(f'Saved generation in {where} was made for another package, source or scope; '
                           'rerun generate with --force to generate again')
