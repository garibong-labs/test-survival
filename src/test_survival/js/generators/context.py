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
IDENTIFIER = re.compile(r'[A-Za-z_$][A-Za-z0-9_$]*')


def variable(package):
    name = re.sub(r'[^A-Za-z0-9_$]', '_', package.split('/')[-1])
    return name if not name[:1].isdigit() else '_'+name


def access_paths(exposed, name):
    """The names under which `exposed` (name: function name) holds a function, the shortest first."""
    return sorted((p for p, fn in exposed.items() if fn == name), key=lambda p: (p.count('.'), p != name, len(p), p))


def member(keys):
    """JavaScript for the property that a list of keys leads to: `.a`, `['a-b']`, `.a['b.c']`."""
    return ''.join('.'+key if IDENTIFIER.fullmatch(key) else '['+json.dumps(key)+']' for key in keys)


def literal(text):
    """A JavaScript string literal: single-quoted as the prompts write them, escaped where that would not hold the text."""
    return f"'{text}'" if re.fullmatch(r"[^'\\\x00-\x1f\u2028\u2029]*", text) else json.dumps(text)


def probed(answer, specifiers):
    """A module-access answer, or None when it is not what the helper writes."""
    try:
        if (answer['specifier'] in specifiers and IDENTIFIER.fullmatch(answer['variable'])
                and all(isinstance(f['name'], str) and isinstance(f['own'], bool) and all(isinstance(k, str) for k in f['keys'])
                        for f in answer['functions'])):
            return answer
    except (KeyError, TypeError):
        pass
    return None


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
    # A context saved while two files could share a key is built again.
    if (saved is not None and saved.get('identity') == identity
            and len({module['key'] for module in saved['modules']}) == len(saved['modules'])):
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
    result = dict(package=package, variable=variable(package), modules=modules, identity=identity)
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


def shortest(found, name):
    """Lists of keys that lead to the function `name`, the one a test should use first."""
    return sorted(found, key=lambda keys: (len(keys), keys[-1:] != [name], len(member(keys)), keys))


def access(exp, config, context):
    """How a test reaches the scope functions: `modules` (module_access) and `package` (package_access).

    Kept beside the focal context and not in it, so the generations saved for
    that context stay valid, and checked again when the timeout or the install
    and build settings change.
    """
    path = exp/'population/js-module-access.json'
    timeout = config['runner']['timeouts']['compile']
    # What a checkout at t holds besides the source: how it is installed and built.
    identity = dict(context=context['identity'], timeout=timeout, build=config['project']['build'],
                    javascript=config['javascript'], helper=hashlib.sha256(MODULE_ACCESS.read_bytes()+DEFINING_FILE.read_bytes()).hexdigest(),
                    package_helper=hashlib.sha256(PACKAGE_ACCESS.read_bytes()+DEFINING_FILE.read_bytes()).hexdigest())
    saved = read_json(path)
    if saved is not None and saved.get('identity') == identity:
        return saved
    root, ask = prober(exp, config)

    modules = {}
    for module in context['modules']:
        file = module['file']
        specifiers = [f"{context['package']}/{name}" for name in dict.fromkeys((re.sub(r'\.js$', '', file), file))]
        name = variable(re.sub(r'\.(m|c)?js$', '', file.rsplit('/', 1)[-1]))
        answer = probed(ask(MODULE_ACCESS, str(root/file), name, *specifiers), specifiers)
        if answer is None:
            continue
        functions = []
        for function in module['functions']:
            named = [f for f in answer['functions'] if f['name'] == function['name']]
            found = shortest([f['keys'] for f in named], function['name'])
            declared = shortest([f['keys'] for f in named if f['own']], function['name'])
            functions.append(dict(name=function['name'], call=answer['variable']+member(found[0]) if found else None,
                                  own=answer['variable']+member(declared[0]) if declared else None))
        modules[module['key']] = dict(specifier=answer['specifier'], variable=answer['variable'], functions=functions)
    package = {}
    answer = ask(PACKAGE_ACCESS, context['package'], *(str(root/module['file']) for module in context['modules']))
    names = [{function['name'] for function in module['functions']} for module in context['modules']]
    try:
        exposed = [(f['name'], f['keys'], f['files']) for f in answer['functions']
                   if isinstance(f['name'], str) and all(isinstance(k, str) for k in f['keys'])
                   and all(isinstance(i, int) and 0 <= i < len(names) for i in f['files'])]
    except (KeyError, TypeError):
        exposed = []
    for name, keys, holders in exposed:
        # The scope file that defines the function, when it declares that name too.
        for index in holders:
            if name in names[index]:
                package.setdefault(context['modules'][index]['key'], {}).setdefault(name, []).append(keys)
    package = {key: [dict(name=name, keys=shortest(found, name)[0]) for name, found in functions.items()]
               for key, functions in package.items()}
    result = dict(identity=identity, modules=modules, package=package)
    write_json(path, result)
    return result


def module_access(exp, config, context):
    """How a test loads each scope module itself, by module key.

    A module has an entry when `require('<package>/<file>')` from a test loads
    that very file at t: the specifier, a variable name a test can declare and,
    for each function, the expression that reaches a function of that name
    through the loaded module (`call`) and the one that reaches the function
    this file defines (`own`: the module can expose another file's function
    under the same name). It has none when the package does not let a test load
    the file (an `exports` map that leaves it out, a source Node cannot load as
    it is, a module that does not load within the compile timeout); a test then
    reaches it through the package.
    """
    return access(exp, config, context)['modules']


def package_access(exp, config, context):
    """The functions of each scope module that the package exposes, by module key: name and keys.

    The package's function belongs to the scope file that defines it: the file
    V8 compiled it from or, for built code, the source its bundle's source map
    names (the same two cases in which coverage is counted in a production
    file). A function defined anywhere else belongs to no module, whatever its
    name.
    """
    return access(exp, config, context)['package']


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
    package = context['package']
    call = next((f['own'] for f in (access or {}).get('functions', []) if f['name'] == function['name']), None)
    keys = next((f['keys'] for f in exposed if f['name'] == function['name']), None)
    if call is not None:
        loads, name, holder, keys = access['specifier'], access['variable'], 'module', None
        how = f"The test loads the focal module itself, the file `{module['file']}` of the npm package `{package}`, with"
    elif keys is not None:
        loads, name, holder = package, context['variable'], 'package'
        call = name+member(keys)
        how = f'The test loads the npm package `{package}` with'
    else:
        return None
    usage = (f'{how} `const {name} = require({literal(loads)});` and calls the focal function as `{call}`. '
             + library_rule(package))
    return dict(holder=holder, loads=loads, specifier=literal(loads), variable=name, call=call, keys=keys,
                member=call[len(name):], usage=usage)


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
