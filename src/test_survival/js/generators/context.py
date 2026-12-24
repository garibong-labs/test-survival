"""What every JavaScript generator is told about the code under test."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

from ...io import read_json, write_json
from ..adapter import JavaScriptAdapter

MODULE_ACCESS = Path(__file__).with_name('module-access.js')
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
                and all(isinstance(f['name'], str) and all(isinstance(k, str) for k in f['keys']) for f in answer['functions'])):
            return answer
    except (KeyError, TypeError):
        pass
    return None


def module_key(file):
    return re.sub(r'\.(m|c)?js$', '', file).replace('/', '.')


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
    if saved is not None and saved.get('identity') == identity:
        return saved
    adapter = JavaScriptAdapter(exp, config)
    root = adapter.root(0)
    package = adapter.package_name(root)
    exported = adapter.node('exports.js', root, cwd=root)
    modules = []
    for row in scope['classes']:
        functions = []
        for name in row['functions']:
            paths = access_paths(exported, name)
            functions.append(dict(name=name, access=paths[0] if paths else None, aliases=paths[1:]))
        modules.append(dict(key=module_key(row['file']), file=row['file'], source=(root/row['file']).read_text(),
                            functions=functions))
    result = dict(package=package, variable=variable(package), modules=modules, identity=identity)
    write_json(path, result)
    return result


def module_access(exp, config, context):
    """How a test loads each scope module itself, by module key.

    A module has an entry when `require('<package>/<file>')` from a test loads
    that very file at t: the specifier, a variable name a test can declare and,
    for each function, the expression that reaches it through the loaded
    module. It has none when the package does not let a test load the file (an
    `exports` map that leaves it out, a source Node cannot load as it is, a
    module that does not load within the compile timeout); a test then reaches
    it through the package. Kept beside the focal context and not in it, so the
    generations the other generators saved for that context stay valid, and
    checked again when the timeout or the install and build settings change.
    """
    path = exp/'population/js-module-access.json'
    timeout = config['runner']['timeouts']['compile']
    # What a checkout at t holds besides the source: how it is installed and built.
    identity = dict(context=context['identity'], timeout=timeout, build=config['project']['build'],
                    javascript=config['javascript'], helper=hashlib.sha256(MODULE_ACCESS.read_bytes()).hexdigest())
    saved = read_json(path)
    if saved is not None and saved.get('identity') == identity:
        return saved['modules']
    adapter = JavaScriptAdapter(exp, config)
    root = adapter.root(0)
    folder = adapter.work/'module-access'
    adapter.link_modules(folder, root, [])
    out = folder/'answer.json'
    modules = {}
    for module in context['modules']:
        file = module['file']
        specifiers = [f"{context['package']}/{name}" for name in dict.fromkeys((re.sub(r'\.js$', '', file), file))]
        name = variable(re.sub(r'\.(m|c)?js$', '', file.rsplit('/', 1)[-1]))
        out.unlink(missing_ok=True)
        # The module is loaded where tests run, the checkout, and resolved from a
        # test's folder. What it prints is not read: the helper answers in a file.
        try:
            subprocess.run(['node', str(MODULE_ACCESS), str(out), str(folder), str(root/file), name, *specifiers],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                           timeout=timeout, cwd=root, env=adapter.environment())
            answer = probed(read_json(out), specifiers)
        except (subprocess.TimeoutExpired, ValueError):
            answer = None
        if answer is None:
            continue
        functions = []
        for function in module['functions']:
            found = sorted((f['keys'] for f in answer['functions'] if f['name'] == function['name']),
                           key=lambda keys: (len(keys), keys[-1:] != [function['name']], len(member(keys)), keys))
            functions.append(dict(name=function['name'], call=answer['variable']+member(found[0]) if found else None))
        modules[module['key']] = dict(specifier=answer['specifier'], variable=answer['variable'], functions=functions)
    out.unlink(missing_ok=True)
    write_json(path, dict(identity=identity, modules=modules))
    return modules


def library_rule(package):
    """What a generated test may import: what every checkout has."""
    return f"Use only Node's built-in modules and the package `{package}` in the test; do not import any other library."


def reach(context, module, function, access=None):
    """How a test of one function loads and calls it, or None when no name leads to the function.

    With `access` (the module's entry of module_access) the test loads the
    module file itself when that module exposes the function. Otherwise it goes
    through the package, when the package exposes the function. `loads` is the
    specifier and `specifier` the same as a JavaScript string literal.
    """
    package = context['package']
    call = next((f['call'] for f in (access or {}).get('functions', []) if f['name'] == function['name']), None)
    if call is not None:
        loads, name, holder, path = access['specifier'], access['variable'], 'module', None
        how = f"The test loads the focal module itself, the file `{module['file']}` of the npm package `{package}`, with"
    elif function['access']:
        loads, name, holder, path = package, context['variable'], 'package', function['access']
        call = f'{name}.{path}'
        how = f'The test loads the npm package `{package}` with'
    else:
        return None
    usage = (f'{how} `const {name} = require({literal(loads)});` and calls the focal function as `{call}`. '
             + library_rule(package))
    return dict(holder=holder, loads=loads, specifier=literal(loads), variable=name, call=call, access=path, usage=usage)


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
